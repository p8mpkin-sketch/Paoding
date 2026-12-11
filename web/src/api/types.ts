// 线格式类型：图服务 HTTP 绑定的应答与请求（graph/SPEC.md「HTTP 绑定」，HMI 设计 §11.2、§14）。
//
// 本文件是生成物，不要手改：改 graph/src/paoding_graph/wire_schema.py，再跑
//   uv run python scripts/gen-types.py
// CI 用 --check 比对；图服务的测试用同一份 schema 严格校验真应答。

// ---------- 规格已定（§3.1.2、§3.2.2、§3.5.2） ----------

export type ArtifactId = string;
export type Risk = "r0" | "r1" | "r2";
export type Level = "E0" | "E1" | "E2" | "E3d" | "E3" | "X";
/** delivered 只来自开放道的交付（docs/design/open-lane/ §5.1）：未经判定，永不计入 solved。 */
export type Terminal = "solved" | "accepted" | "delivered" | "unsolved";
export type Grade = "decisive" | "consistent" | "advisory";
export type ActorKind = "human" | "sinan" | "adapter" | "judge" | "executor" | "watchdog" | "graph";
export type Actor = { kind: ActorKind; id: string; session?: string; role?: string };
export type Event = {
  v: 1;
  seq: number;
  problem_id: string;
  ts: number;
  actor: Actor;
  kind: string;
  body: Record<string, unknown>;
  idem_key: string;
  prev_hash: string;
  hash: string;
};
export type Profile = { info: "complete" | "partial"; judge: "hard" | "costly" | "deferred" | "none"; reversibility: Risk };
export type ProfileAxis = "info" | "judge" | "reversibility";
export type Budget = { usd_milli: number; wall_s: number; tokens?: number };
export type VaultRef = { vault: string; digest: string };
/** 对照判据（§3.3.3）：同规格、异输入，只用于观察类论断。 */
export type Control = { inputs: ArtifactId[] };
export type Check = {
  judge_id: string;
  spec_ref?: ArtifactId;
  expect?: Record<string, unknown>;
  sealed?: VaultRef[];
  control?: Control;
};
/** 运行时扩权追加的规则带 granted（谁在哪个序号按哪条申请批的）；撤销的规则留在原位、带 revoked 序号。 */
export type ScopeRule = {
  resource: string;
  pattern: string;
  actions: string[];
  risk: Risk;
  granted?: { seq: number; by: string; request: string };
  revoked?: number;
  /** 开题时写下的规则出自题面的哪里（体质修炼 006-7）：题面文本里的码位区间 [start, end) 与第几句（从 1 起）；picked 为真是默认不进（引用材料里的、只是参考的）而人勾上的。任务页“开题时即可访问”读它。 */
  from?: { start: number; end: number; sentence: number; picked?: boolean };
};
/** 一句话开题的出处账引用与道别（增量 13）；policy 只在练习道，由图服务从信封抄入。 */
export type DraftRef = { record: ArtifactId; lane: "practice" | "confirm" | "open"; policy?: { version: number; digest: string } };
export type Origin = { statement_ref: ArtifactId; materials: ArtifactId[]; draft?: DraftRef };
export type Env = { base: string; baseline_ref: string };
/** 验收清单的一条（宪章 D3、02 §3.3）：只许原文区间或人写；编号由图服务分配，提交时不接受。 */
export type AcceptanceInput = { text: string; src: "span" | "human"; needs?: "artifact" | "note" };
export type AcceptanceItem = AcceptanceInput & { id: string };
export type Authority = "local" | "external" | "human" | "self";
/** 按判定来源分列的计数（external-verdict §5.7、宪章裁决附加 1）：accepted 只出现在 human 一行，delivered 只出现在 self 一行（开放道，open-lane §5.2）。 */
export type AuthorityTally = { problems: number; solved: number; accepted: number; delivered: number; unsolved: number; open: number };
export type AcceptCheck = { id: string; verdict: "pass" | "fail"; ref?: ArtifactId; note?: string };
export type AcceptRecord = { seq: number; decision: "accept" | "reject"; checks: AcceptCheck[]; reason?: string };
/** 任务能查哪些资料（资料库第二期，K3）：auto 所有对全部任务可见的；pick 只这几份；off 不挂检索工具。 */
export type KnowledgePref = { mode: "auto" | "pick" | "off"; pick?: string[] };
/** 任务级偏好（宪章 03 §3.1）：model 为设置页已登记的模型档案名；knowledge 见 KnowledgePref。 */
export type TaskPrefs = {
  model?: string;
  knowledge?: KnowledgePref;
  /** 无人值守（体质修炼 013）：没有人会答求助，要等的求助一律拒 */
  unattended?: boolean;
};
/** 开放道的必做自检项（open-lane §4.2）：原文里的检查命令；会话交付前自己跑、如实报告，判官不重放。 */
export type SelfCheckInput = { text: string; src: "span" | "human" };
export type SelfCheckItem = SelfCheckInput & { id: string };
/** open_problem 的事件体。没有 profile 字段：画像是派生量，提交时不接受（HMI §3.2 强制点）。题目 id 在批次外层。 */
export type ProblemInput = {
  title: string;
  origin: Origin;
  goal: {
    statement: string;
    accept: "judge" | "human" | "open";
    /** 判定道必填；开放道（accept=open）没有 */
    check?: Check;
    /** 判定道必填；开放道没有 */
    max_attempts?: number;
    acceptance?: AcceptanceInput[];
    self_checks?: SelfCheckInput[];
  };
  scope: ScopeRule[];
  budget: Budget & { verify_share: number; bootstrap_share: number };
  env: Env;
  judges: string[];
  prefs?: TaskPrefs;
};
export type ArtifactClass = "exec" | "judge" | "input" | "authored" | "knowledge";
/** knowledge 类的出处（资料库第二期）：书库里的资料、版本、段落与位置。登记人只能是书库的组件令牌。 */
export type KnowledgeRef = { source: string; revision: number; chunk: string; locator: string };
export type ExecRecord = {
  sandbox_id: string;
  base: string;
  baseline_ref: string;
  tool: string;
  command: string;
  cwd: string;
  exit_code: number | null;
  touched: string[];
  started_at: number;
  ended_at: number;
  truncated: boolean;
  killed?: string | null;
  stdout_ref?: string | null;
  stderr_ref?: string | null;
};

// ---------- 读端点 ----------

export type RegisterName = "证据" | "叙述" | "人" | "估";
/** 凡文字内容都是这个形状。语域由服务端按出处类别查表给出；渲染只认 register，不看内容。 */
export type Tagged<T = string> = { src: string; register: RegisterName; value: T };
/** 视图端点的统一外壳。as_of 是这份投影对应的序号（全局 seq）；view_hash = sha256(JCS(视图))。 */
export type Envelope = { as_of: number; head: number; view_hash: string; state_hash?: string };
export type Badge = { judge_id: string; version: string | null; grade: Grade | null; kind: string | null; label: string };
export type VerdictRow = {
  seq: number;
  result: "pass" | "fail" | "inconclusive";
  judge: string;
  version: string;
  grade: Grade | null;
  candidate: ArtifactId | null;
  request: string;
  evidence: ArtifactId[];
};
/** 判据卡：Goal、带判据的 Intent、观察类论断同形。 */
export type Predicate = Badge & {
  target: string;
  spec_ref: ArtifactId | null;
  spec_hash: string | null;
  expect: Record<string, unknown>;
  sealed: VaultRef[];
  max_attempts: number | null;
  attempts_used: number | null;
  level: Level | null;
  level_word: string | null;
  fail_means: "refuted" | "not_yet";
  verdicts: VerdictRow[];
};
export type IntentState = "open" | "blocked" | "leased" | "done" | "achieved" | "needs_human" | "abandoned";
export type Decision = { decision: "approve" | "deny"; by: string; seq: number; reason: Tagged };
/** 论断的公共部分；grounds 的形状随层而变。 */
export type FactBase = {
  id: string;
  type: "fact";
  seq: number;
  claim_type: "observation" | "inference";
  level: Level;
  level_word: string;
  unstable: boolean;
  disputed: boolean;
  stale: boolean;
  title: Tagged;
  summary: Tagged;
  premises: string[];
  yielded_by: string | null;
  session: string | null;
  predicate: Predicate | null;
};
export type FactNode = FactBase & { grounds: ArtifactId[] };
export type IntentNode = {
  id: string;
  type: "intent";
  seq: number;
  status: IntentState;
  risk: Risk;
  level: Level | null;
  level_word: string | null;
  title: Tagged;
  summary: Tagged;
  premises: string[];
  budget: Budget;
  session: string | null;
  needs_scope: ScopeRule[];
  gate: boolean;
  approvals: unknown[];
  attempts: number;
  predicate: Predicate | null;
  decision: Decision | null;
  expected_gain: Tagged<number> | null;
  leases?: string[];
};
export type HintNode = {
  id: string;
  type: "hint";
  seq: number;
  /** Hint 事件的 ts（裁决 005-7） */
  ts: number | null;
  author: string;
  closed: boolean;
  about: string | null;
  text: Tagged;
  /** 这句指导答复了哪几条求助（体质修炼 006-5） */
  answers?: string[];
};
export type GraphNode = FactNode | IntentNode;
export type GroundRef = { id: ArtifactId; class: ArtifactClass; src: string; register: RegisterName; hash: string; size: number };
export type FactEvidence = FactBase & {
  problem_id: string;
  grounds: GroundRef[];
  /** 整条前提链上的“无证据根”（H6，裁决 005-4），由图服务算。 */
  no_evidence_root: boolean;
  body_ref: ArtifactId | null;
};
export type IntentEvidence = IntentNode & {
  problem_id: string;
  leases: string[];
  /** 整条前提链上的“无证据根”（H6，裁决 005-4），由图服务算。 */
  no_evidence_root: boolean;
};
export type HintEvidence = HintNode & { problem_id: string };
export type NodeEvidence = Envelope & (FactEvidence | IntentEvidence | HintEvidence);
export type LeaseRow = {
  id: string;
  kind: string;
  holder: string;
  reserve: Budget;
  issued_seq: number;
  expires_at: number;
  active: boolean;
  target?: string;
  outcome?: string;
  ended_seq?: number;
  transcript_ref?: string | null;
  reflect?: boolean;
  /** 会话形态 id@ver（焚决 F3）；旧租约没有，按席位推 */
  form?: string;
};
export type ProblemHead = {
  id: string;
  title: Tagged;
  closed: boolean;
  terminal: Terminal | null;
  terminal_badge: Badge;
  opened_seq: number;
  opened_ts: number;
  closed_seq: number | null;
  profile: Profile;
};
/** 功法：品阶与摘要（焚决 F3） */
export type Gongfa = { jie: number; digest: string };
/** 人改钉一道在跑的题的功法（体质修炼 003 T4-4） */
export type Repin = { seq: number; ts: number; to: Gongfa; reason: string };
export type ProfileOverride = { axis: ProfileAxis; value: string; derived: string | null; by: string; seq: number; reason: Tagged };
export type JudgeRequestRow = {
  id: string;
  seq: number;
  target: string;
  judge_id: string;
  candidate: ArtifactId | null;
  verdict_seq: number | null;
};
export type StatusView = Envelope & {
  problem: ProblemHead & {
    now_ts: number;
    derived_profile: Profile;
    profile_overrides: ProfileOverride[];
    scope: ScopeRule[];
    env: Env;
    judges: string[];
    origin: Origin;
    prefs?: TaskPrefs;
    /** 开题时的功法（焚决 F3）；旧题没有，读作第 0 阶 */
    gongfa?: Gongfa;
    /** 人改钉的功法（体质修炼 003）；最后一条即此刻生效的 */
    repins?: Repin[];
    /** 执行模型（体质修炼 006-1）：continuous 即做到做完为止；没有即班次模型 */
    exec_model?: "continuous";
  };
  goal: {
    statement: Tagged;
    accept: "judge" | "human" | "open";
    /** 开放道的判据卡是空的：没有判官、等级与裁决 */
    predicate: Predicate;
    /** 判定来源；缺省即 local */
    authority?: Authority;
    acceptance?: AcceptanceItem[];
    acceptance_ready?: number | null;
    accept_log?: AcceptRecord[];
    self_checks?: SelfCheckItem[];
    deliveries?: Delivery[];
    feedback?: "adopted" | "rejected" | "none";
    follow_ups?: FollowUp[];
    halted?: { seq: number };
    idle_close_at?: number | null;
    /** 做完模型的求助（体质修炼 006-5）；有过求助才给 */
    asks?: Ask[];
    /** 做完模型的计划（体质修炼 010）；列过计划才给 */
    plan?: PlanItem[];
    /** 做完模型交给子任务的项（体质修炼 011）；分过才给 */
    spawns?: Spawn[];
  };
  facts: FactNode[];
  intents: IntentNode[];
  hints: HintNode[];
  leases: LeaseRow[];
  requests: JudgeRequestRow[];
  review: boolean;
  closeout: unknown[];
  /** 做完模型的题此刻的状态（体质修炼 006-4）；关了的题、别的题没有 */
  run?: RunState;
};
/** 做完模型（17 §3.1 的 I-run）：没关的任务任何时刻恰好处在这七种状态之一，由内核从事件账派生。working 在做；scheduling 正在安排；retrying 出了故障、正在重试；asked 智能体停了、在等你；halted 你叫停了；exhausted 预算或时间用完；delivered 已交付。 */
export type RunState = {
  state: "working" | "scheduling" | "retrying" | "asked" | "halted" | "exhausted" | "delivered";
  /** working：在途的求解租约 */
  lease?: string;
  /** retrying：最近连续以故障结束的求解租约数 */
  fails?: number;
  /** asked：最早一条没答复的、要等的求助 */
  ask?: string;
  /** halted：叫停事件的 seq */
  seq?: number;
  /** exhausted：到了哪条界限。继续要追加的就是这一条（FollowUpInput）；wall_s 不必追加 */
  axis?: "usd_milli" | "tokens" | "wall_s";
  /** delivered：这一轮最后一次交付 */
  delivery?: string;
  /** delivered：那次交付的结局 */
  outcome?: "answered" | "partial" | "blocked";
  /** 等人批的访问申请数；可以与任何一种状态同时出现，没有时不带 */
  requests_pending?: number;
};
/** 做完模型的题的钟，取视图所在序号的事件时钟（不读本机时间）。用掉的墙钟与哮天犬判到点是同一个函数。 */
export type RunClock = {
  /** 这一轮用掉的墙钟（秒）：从开题或最后一次追问起，扣掉要等的求助等人的时段 */
  wall_used_s: number;
  /** 题的墙钟上限（秒）；每一轮都是这个数 */
  wall_cap_s: number;
  /** 时限的时刻（毫秒）；没有时限、或外部时限还没绑定的题不带 */
  deadline_at?: number;
  /** 时限从哪来：local 开题时给的，external 外部平台给的 */
  deadline_source?: "local" | "external";
};
/** 求助（体质修炼 006-5）：不是交付，任务不结束。人用带 answers 的 hint 答复。 */
export type Ask = {
  id: string;
  seq: number;
  ts: number;
  lease: string;
  question: Tagged;
  tried: Tagged[];
  needs: Tagged[];
  /** true：没有别的可做了，停下等；false：问了，接着做别的 */
  wait: boolean;
  answered: { hint: string; seq: number } | null;
};
export type GroundBrief = { id: ArtifactId; class: ArtifactClass };
/** 计划的一项（体质修炼 010，17 §9.2）。会话写的，不是证据，不进等级、不影响终态；历次更新在账里，按 as_of 回放看得到每一项什么时候改成了什么。 */
export type PlanItem = {
  /** 第几项，从 1 起按次序；不删，不做了的项标 done 或 stuck */
  id: number;
  title: Tagged;
  /** 没开始、在做、已完成、卡住 */
  state: "todo" | "doing" | "done" | "stuck";
  /** 一句话：做到哪了，或卡在哪；可以是空的 */
  note: Tagged;
  refs: GroundBrief[];
  /** 这一项最后一次更新的那条 plan 事件 */
  seq: number;
  ts: number;
  /** 写这次更新的求解租约 */
  lease: string;
};
/** 主循环交给子任务的一项（体质修炼 011，17 §8.5）。子任务各自的上下文与花费，不交付、不求助、不再分，只写回它那一项计划；没花完的钱回到主循环。 */
export type Spawn = {
  /** 子任务编号 sp_<seq> */
  id: string;
  /** 交给它的计划项 */
  item: number;
  /** 主循环写的交代 */
  brief: Tagged;
  /** 等着派、在做、写回了、没写回就结束了、没派出去这一轮就过去了 */
  state: "pending" | "running" | "done" | "failed" | "dropped";
  /** 分出它的那条 spawn 事件 */
  seq: number;
  ts: number;
  /** 分出它的主循环租约 */
  lease: string;
  /** 从主循环的预留里分给它的钱；没有的是钱池的子任务，领租约时从题里剩下的钱里定（体质修炼 015） */
  usd_milli?: number;
  /** 给它的时限（秒）；没给就跟题的时限走 */
  wall_s?: number;
  /** 为它领的那条租约；还没领没有 */
  sub_lease?: string;
  /** 那条租约记下的花费 */
  spent_usd_milli?: number;
  /** 那条租约结束时的结局 */
  outcome?: string;
};
/** 开放道的一次交付（open-lane §3.4）。内核只校验依据真实存在、类别可采信，不校验结论对不对；supported=false 即这条主张没有任何留档支撑。 */
export type Delivery = {
  id: string;
  seq: number;
  lease: string;
  outcome: "answered" | "partial" | "blocked";
  answer: ArtifactId | null;
  claims: { text: Tagged; refs: GroundBrief[]; supported: boolean; cited: boolean }[];
  self_check: { what: Tagged; result: "pass" | "fail" | "skipped"; refs: GroundBrief[]; item?: string }[];
  unverified: Tagged[];
  needs: Tagged[];
  /** 这次交付的复核（地图 Q34）；没有复核不出现 */
  review?: Review;
};
/** 复核读数：主张几条、有据几条、引用与主张不符几条、看不出几条；自检重跑过与不过各几条。 */
export type ReviewReadings = {
  claims: number;
  supported: number;
  unsupported: number;
  unclear: number;
  reruns: { pass: number; fail: number; not_rerun: number };
  counterexamples: number;
};
/** 开放道交付的独立复核（open-lane §3.6，地图 Q34）：只给读数，不改终态、不拦交付；意见是复核会话写的（叙述），读数由确定性代码数出。 */
export type Review = {
  id: string;
  seq: number;
  lease: string;
  readings: ReviewReadings;
  claims: { claim: number; verdict: "supported" | "unsupported" | "unclear"; note: Tagged; refs: GroundBrief[] }[];
  reruns: { check: number; result: "pass" | "fail" | "not_rerun"; refs: GroundBrief[]; note?: Tagged }[];
  counterexamples: Tagged[];
  summary: Tagged;
};
/** 人在交付之后的追问（地图 Q31）：回到求解，带着工作区与上一轮交付。做完模型的题停在预算或时间用完、或叫停而没有交付时也能追问，这时 after_delivery 为空、带 resume。 */
export type FollowUp = {
  id: string;
  seq: number;
  text: Tagged;
  after_delivery: string | null;
  /** 没有交付时的追问（体质修炼 006-3）：从哪一种停继续 */
  resume?: "exhausted" | "halted";
};
/** 追问的提交体（操作 follow_up）。追加按需要：追加之后求解会话能用的余量不低于新上限的 10% 即可，金额与 token 两条轨各看各的；不够即 over_budget，消息里写明受限的是哪一条。 */
export type FollowUpInput = {
  text: string;
  seen: { seq: number };
  /** 追加的金额（毫美元，正整数）；追加后的题预算受单题硬顶管 */
  budget_add_usd_milli?: number;
  /** 追加的 token（个数，正整数）。只用于做完模型、开题时设了 token 上限的题（体质修炼 006-3）；受限的是 token（exhausted 的 axis 为 tokens）时必须附它，只追加金额会被拒。没有单题硬顶 */
  budget_add_tokens?: number;
};
/** why：needs_human（待审批的 Intent）、stalled（停滞，target 为题目 id）；开放道另有 delivered、blocked（交付了，等人看）；M1 起还有续期门等。做完模型的题（体质修炼 006）没有 stalled，另有 exhausted（预算或时间用完）、halted（叫停后没有交付）、asked（求助，target 为求助的 id）。 */
export type HumanWorkItem = {
  kind: "human";
  target: string;
  why: string;
  /** why=exhausted：到了哪条界限 */
  axis?: "usd_milli" | "tokens" | "wall_s";
  /** why=asked：这条求助标了要等（不答就不再派工） */
  wait?: true;
};
export type WorkItem =
  | { kind: "bootstrap" | "recall" }
  | { kind: "solve"; target?: string }
  | { kind: "reason"; reflect?: boolean }
  | { kind: "explore" | "judge" | "verify"; target: string }
  | { kind: "rejudge"; target: string; judge: string; version: string; candidate: ArtifactId | null }
  | HumanWorkItem;
export type WorkView = Envelope & { items: WorkItem[] };
export type Frontier = {
  hints: string[];
  human: HumanWorkItem[];
  disputed: string[];
  intents: string[];
  premises: string[];
  facts: string[];
};
export type GraphView = Envelope & { layer: string; items: unknown[]; next_after_seq: number | null; total: number; frontier: Frontier };
/** 题预算上限；没设的轴不出现。 */
export type BudgetCap = { usd_milli?: number; tokens?: number; wall_s?: number };
export type BudgetResponse = Envelope & {
  cap: BudgetCap;
  spent: Budget;
  reserved: Budget;
  by_kind: Record<string, Budget>;
  verify_spent: Budget;
  marks: number[];
  percent: { spent: number; committed: number };
  mark_lines: number[];
  mark_seqs: number[];
  verify_share: number;
  bootstrap_share: number;
  wall: { cap_s: number; elapsed_s: number };
  review: boolean;
  /** 按会话的花费（地图 Q15）；各行之和等于 spent */
  by_lease?: LeaseCost[];
  /** 顶部状态条要的钟（体质修炼 006 第十八节）；与状态视图的 run 同在同不在。不放状态视图：那里的摘要随黄金日志冻结（焚决 R1） */
  run_clock?: RunClock;
};
export type ArtifactView = Envelope & {
  id: ArtifactId;
  problem_id: string;
  hash: string;
  size: number;
  media_type: string;
  class: ArtifactClass;
  parents: ArtifactId[];
  producer: { actor: string; session?: string };
  seq: number;
  src: string;
  register: RegisterName;
  exec: ExecRecord | null;
  knowledge?: KnowledgeRef;
};
export type CardKind = "approval" | "closeout" | "extension" | "dispute" | "scope";
export type CardResponse<F = Record<string, unknown>, D = Record<string, unknown>> = Envelope & {
  /** 进 card_hash 的部分：只含与这一个决定有关的字段（参考模型的投影）。 */
  card: { kind: CardKind; target: string; fields: F };
  card_hash: string;
  /** 排版用的附带信息，不进 card_hash；估值只在这里（I8）。 */
  display: D;
};
export type ApprovalPremise = {
  id: string;
  level: Level;
  disputed: boolean;
  unstable: boolean;
  stale: boolean;
  controlled: boolean;
  waived: boolean;
};
export type ApprovalFields = {
  risk: Risk;
  budget: unknown;
  done: unknown;
  tests: string[];
  needs_scope: unknown;
  rollback: unknown;
  premises: ApprovalPremise[];
};
export type DisplayPremise = { id: string; type: "fact" | "intent"; level: Level | null; level_word: string | null; title: Tagged };
export type ApprovalDisplay = {
  status: IntentState;
  title: Tagged;
  summary: Tagged;
  reserve: Budget;
  lease_note: string;
  rollback: Tagged | null;
  predicate: Predicate | null;
  premises: DisplayPremise[];
  disputes: unknown[];
  needs_scope: ScopeRule[];
  scope: ScopeRule[];
  expected_gain: Tagged<number> | null;
  rollback_declared: boolean;
  approve_enabled: boolean;
  decision: Decision | null;
};
/** 扩权卡进 card_hash 的部分（runtime-grants §7.1）：申请的规则（风险已查表）、理由、现有有效范围。 */
export type ScopeCardFields = {
  rules: ScopeRule[];
  why: string;
  status: "pending" | "granted" | "denied";
  auto: boolean;
  scope: ScopeRule[];
  closed: boolean;
};
export type ScopeDecision = {
  decision: "approve" | "deny";
  by: string | null;
  seq: number | null;
  via: ("auto" | "approval") | null;
  policy_version: number | null;
  reason: Tagged;
  /** 人批准时把端口改宽了（体质修炼 006-8）：逐条是批成的地址；没改过不出现 */
  patterns?: string[];
};
export type ScopeDisplay = {
  status: "pending" | "granted" | "denied";
  why: Tagged;
  by: string;
  session: string | null;
  role: string | null;
  intent: string | null;
  auto: boolean;
  blockers: string[];
  /** 逐条：风险表命中的行号（从 1 起），null 即未命中、按缺省 r2；旧事件整项为 null。 */
  risk_rows: (number | null)[] | null;
  /** 批准前后的画像（与开题同一个推导函数）；已决定的申请为 null。 */
  profile: { before: Profile; after: Profile; overridden: string[] } | null;
  risk_choices: Risk[];
  approve_enabled: boolean;
  decision: ScopeDecision | null;
  /** 命中只读白名单（地图 Q36）时的白名单戳；没命中不出现 */
  readonly?: { version: number; digest: string };
  /** 这张卡上人可以把申请的端口改宽成同一台主机的一段端口或整台主机（体质修炼 006-8，grant_scope 的 patterns）；不可以时不出现。 */
  widen?: boolean;
  /** 这道题的会话只开到这一档风险（体质修炼 007：班次模型的开放道题是 r1）。风险高于它的规则批了也连不上；没有题级上限的题不出现（严格道随 Intent 的风险，做完模型的题批了就开）。 */
  ceiling?: Risk;
};
/** 续期卡随 M1 落地（真图服务现在返回 not_enabled）；字段形状是 F1 的暂行约定。 */
export type ExtensionFields = { progress_since_50: string[]; spent_usd_milli: number; cap_usd_milli: number };
export type HintTrace = Envelope & {
  hint: HintNode;
  closed_seq: number | null;
  note: string;
  temporal: { added: string[]; abandoned: string[] };
  exposure: { sessions: string[]; added: string[]; abandoned: string[] } | null;
};
export type ProfilePreview = {
  profile: Profile;
  /** 每轴的推导依据：rule 加若干指针字段（scope_index、judge_id…），按键值原样列出。 */
  basis: { info: Record<string, unknown>; judge: Record<string, unknown>; reversibility: Record<string, unknown> };
};
export type JudgeEntry = { judge_id: string; version: string; grade: Grade; kind: string; max_cost: number };
export type JudgesResponse = { items: JudgeEntry[]; external_resources: string[] };
export type CatalogItem = { name: string; hash: string; size: number; signature: string | null; data: unknown; text: string };
export type Catalog = { items: CatalogItem[] };
export type ProblemItem = ProblemHead & {
  spent_usd_milli: number;
  cap_usd_milli: number | null;
  closed_ts: number | null;
  goal_level: Level | null;
  active: { kind: string; target?: string }[];
  human_todo: number;
  wall: { cap_s: number; elapsed_s: number };
  authority: Authority;
  shelf: "active" | "archived" | "trash" | "purged";
  pinned: boolean;
  trash_until: number | null;
};
export type ProblemsView = Envelope & {
  items: ProblemItem[];
  totals: {
    problems: number;
    /** 只数本地判定的 solved；外部判定与人工验收见 by_authority */
    solved: number;
    spent_usd_milli: number;
    /** 全部花费 ÷ 本地判定的 solved */
    cost_per_solve_usd_milli: number | null;
    by_authority: { local: AuthorityTally; external: AuthorityTally; human: AuthorityTally; self: AuthorityTally };
  };
};
/** GET /v1/readings/open：开放道单独成表（open-lane §5.2，地图 Q35）。只数 authority=self 的题；不进解出率、每解成本与任何对照读数。 */
export type OpenReadingsView = Envelope & {
  problems: number;
  terminals: { delivered: number; unsolved: number; open: number };
  deliveries: number;
  outcomes: { answered: number; partial: number; blocked: number };
  follow_ups: number;
  feedback: { adopted: number; rejected: number; none: number };
  /** 采纳 ÷（采纳 + 不采纳）；没有反馈的题不进分母 */
  adoption_rate: number | null;
  spent_usd_milli: number;
  /** 开放道全部花费 ÷ 交付次数 */
  usd_milli_per_delivery: number | null;
  review: {
    deliveries: number;
    claims: number;
    supported: number;
    unsupported: number;
    unclear: number;
    reruns: { pass: number; fail: number; not_rerun: number };
  };
};
export type EventsResponse = { events: Event[]; head: number; next_after: number };
export type HealthResponse = { ok: boolean; head: number; api: string };

// ---------- 合并读与刻度（P2-1） ----------

export type SnapshotPart = "status" | "view" | "budget" | "work";
/** 四份投影各自的 view_hash。事件流的 view 帧与 snapshot 应答都带它。 */
export type PartsHash = { status: string; view: string; budget: string; work: string };
/** GET /v1/problems/{pid}/snapshot：四份投影与单独的端点同形；`parts=` 只要其中几份。 */
export type SnapshotResponse = {
  as_of: number;
  head: number;
  view_hash: string;
  parts_hash: PartsHash;
  status?: StatusView;
  view?: GraphView;
  budget?: BudgetResponse;
  work?: WorkView;
};
/** 时间轴的一格：每条事件只有 seq、ts、种类；判官裁决另带 result，预算标记另带 mark；扩权的批准与拒绝（grant_scope）另带 decision，图服务批准时带 via，自动批准带信封版本 policy_version。 */
export type WireTick = {
  seq: number;
  ts: number;
  kind: string;
  result?: "pass" | "fail" | "inconclusive";
  mark?: number;
  decision?: string;
  via?: string;
  policy_version?: number;
};
export type TicksResponse = { as_of: number; head: number; ticks: WireTick[]; last_seq: number; head_hash: string | null };
export type LeaseCost = {
  lease: string;
  kind: string;
  usd_milli: number;
  tokens: number;
  active: boolean;
  role?: string;
  model?: string;
};
/** 花费序列的一点：到这条计量为止的累计花费、累计令牌与各会话的累计（毫美元）。 */
export type BudgetPoint = { seq: number; ts: number | null; usd_milli: number; tokens: number; by_lease: Record<string, number> };
/** GET /v1/problems/{pid}/budget/series?step=（地图 Q15、工作台设计 C2）：每 step 条计量一个点，末点等于 /budget 的 spent；点数上限 500，超出时 step 自动放大。 */
export type BudgetSeriesResponse = Envelope & { step: number; n_costs: number; points: BudgetPoint[] };
/** 事件流里一批事件之后的具名帧。 */
export type ViewFrame = { as_of: number; parts_hash: PartsHash };

// ---------- 写 ----------

/** add_intent 之后的几种随后续里程碑启用（规格 3.1.9）；M0 的图服务以 schema_error 拒绝。 */
export type HumanOpKind =
  | "open_problem"
  | "register_artifact"
  | "hint"
  | "approve"
  | "profile_override"
  | "abandon_intent"
  | "close_problem"
  | "add_intent"
  | "extend"
  | "budget_add"
  | "pause"
  | "resume"
  | "rule"
  | "accept"
  | "judge_revoke"
  | "intent_done"
  | "grant_scope"
  | "revoke_scope"
  | "curate"
  | "follow_up"
  | "halt"
  | "repin";
export type Op = { op: HumanOpKind; body: Record<string, unknown> };
export type Seen = { seq: number; card_hash: string };
export type OpResult = { ok: true; id: string | null; seq: number } | { ok: false; code: string; detail?: string; card?: unknown; as_of?: number };
export type ProposalResponse = { ok: boolean; results: OpResult[]; id?: string };
export type ErrorBody = { ok: false; code: string; detail?: string };
