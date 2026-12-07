// 方案分析的纯函数（界面一期）：步骤与状态的说法、预算分段、决定块的生成、引擎自由文本里内部名词的替换。
// 用词照 docs/design/engine-ui §6：界面里不出现设计名词；决定块的关键字是引擎的解析格式，原样保留，只放在折叠的“原文”里。
import type { AnCandidate, AnDecision, AnGate, AnStep, AnalysisDetail, AnalysisRow } from "../api/analysis-types";

export const STEP_ORDER = ["S0", "S1", "S2", "S3", "G1", "S4", "G2", "S5", "G3", "S6"] as const;
export const STEP_WORD: Record<(typeof STEP_ORDER)[number], string> = {
  S0: "立项", S1: "快照", S2: "勘察", S3: "发现", G1: "待你确认", S4: "抽象", G2: "待你确认", S5: "映射", G3: "待你确认", S6: "交接",
};
export const GATE_N: Record<AnGate, 1 | 2 | 3> = { G1: 1, G2: 2, G3: 3 };
/** 每一步的预算软上限按比例分（引擎 budget.STAGE_SHARE，服务端给出）；这三步之外的步骤不单独计。 */
export const STAGE_WORD: Record<string, string> = { S3: "发现", S4: "抽象", S5: "映射" };
export const MODE_WORD: Record<string, string> = { formal: "正式", dry_run: "预评估", from_bang: "从候选方案取", replace: "重新映射" };
export const VIA_WORD: Record<string, string> = { upload: "上传归档", library: "资料库已有", repo: "仓库地址", service: "服务地址", doc: "文档地址", statement: "写在描述里" };
export const FORM_WORD: Record<string, string> = { code: "代码", docs: "文档", service: "在线服务", description: "描述" };

export const SLOT_WORD: Record<string, string> = {
  H1: "会话策略", H2: "调度编排", H3: "工具集", H4: "上下文管理", H5: "知识检索", H6: "可观测性", H7: "结果呈现", H8: "任务解析",
};
/** 模块的中文名（能力配置里在用的那几个）；没有登记的显示 id。 */
export const MODULE_WORD: Record<string, string> = {
  "h1.solo": "单会话执行", "h1.triad": "三角色编排", "h1.recall": "新任务召回", "h2.sinan": "调度器", "h3.base": "基础工具集", "h3.kb": "资料库工具",
  "h4.views-notes": "三层视图和接力笔记", "h5.shuku": "资料库检索", "h5.tongjian-recall": "记忆召回", "h6.workbench": "工作台视图",
  "h6.activity-ledger": "可回放的实时活动流", "h6.pd": "命令行", "h7.result": "结果页", "h8.kaiti": "一句话新建任务", "h1.tunshi": "方案分析",
};
export const moduleName = (ref: string) => MODULE_WORD[ref.split("@")[0]] ?? ref.split("@")[0];

export const GAP_WORD: Record<string, string> = { missing: "缺失", weaker: "更弱", new_dim: "新维度" };
export const STOP_WORD: Record<string, string> = { saturated: "读够了", weak_signal: "信号太弱", budget: "预算到线", focus_excluded: "不在关注范围", budget_cut: "预算截断" };
export const REC_WORD: Record<string, { word: string; tone: "ok" | "" | "off" }> = {
  recommend: { word: "推荐", tone: "ok" }, optional: { word: "可选", tone: "" }, not_recommended: { word: "不推荐", tone: "off" },
};
export const FLAG_WORD: Record<string, string> = {
  license_restricted: "许可证受限，只借思路", injection_flagged_sources: "来源含疑似指令（已忽略）", self_ref: "涉及分析本身",
  profile_stale: "能力剖面过期", needs_new_slot: "需要新模块槽", needs_kernel_split: "需拆出内核变更",
};
export const UNIT_WORD: Record<string, { word: string; tone: "ok" | "live" | "need" | "bad" | "" }> = {
  todo: { word: "未开始", tone: "" }, doing: { word: "进行中", tone: "live" }, done: { word: "完成", tone: "ok" },
  failed: { word: "失败", tone: "bad" }, budget_cut: { word: "预算截断", tone: "need" }, void: { word: "作废（重做）", tone: "" },
};
export const OBS_KIND_WORD: Record<string, string> = { mechanism: "机制", doc_claim: "文档声称", behavior: "行为", interface: "接口", config: "配置" };
export const TIER_WORD: Record<string, string> = { light: "轻量", mid: "标准", heavy: "高性能" };
/** 校验器 V1–V12（10 §12）与核心机制自检 K1–K8 的常规说法。 */
export const CHECK_WORD: Record<string, string> = {
  V1: "结构", V2: "编号", V3: "引用真实", V4: "公式复算", V5: "禁词", V6: "不抄写", V7: "许可证", V8: "模块清单", V9: "内核", V10: "预登记", V11: "与你的决定一致", V12: "金丝雀",
  K1: "结构", K2: "无来源专有名词", K3: "不引用代码结构", K4: "不抄写", K5: "有据", K6: "去来源独立（盲审）", K7: "多种实现", K8: "无指令痕迹",
};
export const BANG_WORD: Record<string, { word: string; tone: "ok" | "live" | "need" | "off" | "" }> = {
  identified: { word: "已识别", tone: "" }, dry_run: { word: "预评估过", tone: "" }, selected: { word: "选中", tone: "live" },
  handed_off: { word: "已交实现线", tone: "live" }, absorbed: { word: "已集成", tone: "ok" }, rejected: { word: "不采纳", tone: "off" },
  excluded: { word: "已排除", tone: "off" }, superseded: { word: "已并入", tone: "off" }, reverted: { word: "已回滚", tone: "off" },
};
/** 置信与难度的拆项（08 §3）。 */
export const PART_WORD: Record<string, string> = {
  c0: "基础", cover: "覆盖", corro: "互证", cap: "上限",
  base: "基础", behavior_slots_minus_1: "多模块槽", extra_ports: "额外接口", new_tool: "新工具", kernel_split: "拆内核变更",
  a1_infeasible: "无法照搬", run_only_emergent: "新增指标只能运行时量",
};
export const ARTIFACT_KIND_WORD = { material: "你给的材料", exec: "执行输出", analysis: "分析写的" } as const;

/** 引擎自由文本里混着的内部名词 → 常规词（E-U4 之前的过渡；引擎线把禁词扩到所有自由文本后，这张表只是兜底）。长词在前。 */
const PLAIN: [RegExp, string][] = [
  [/闸点\s*([123])/g, "第 $1 次确认"],
  // 集成记录的判定与原方案对照（演进页读的是判定函数写下的理由）
  [/原形门/g, "原方案对照"], [/不及原形/g, "不及原方案"], [/原形臂/g, "原方案臂"], [/原形适配/g, "原方案接入"], [/原形/g, "原方案"],
  [/（异火）/g, "（外部方案优势）"], [/（本火）/g, "（基线保障）"], [/（新生）/g, "（新增）"], [/（共有）/g, "（通用）"],
  [/同火对照/g, "基线复跑"], [/异火单炼/g, "外部方案移植"], [/合火/g, "融合方案"], [/本火/g, "基线"], [/品阶/g, "版本"], [/炼化/g, "集成"], [/反噬/g, "回归"],
  [/体质改动/g, "内核改动"], [/体质/g, "内核"],
  [/遮蔽视图/g, "去来源视图"], [/火位锁/g, "模块槽占用"], [/新火/g, "新模块"], [/定阶/g, "定版"], [/常设留出/g, "固定留出集"],
  [/异火榜/g, "候选方案"], [/异火/g, "外部方案"], [/火意/g, "核心机制"], [/火序/g, "集成顺序"], [/火位/g, "模块槽"], [/火组/g, "模块组"],
  [/功法/g, "能力配置"], [/(?<!能力)剖面/g, "能力剖面"], [/炼档/g, "集成记录"],
  [/识火/g, "发现"], [/萃意/g, "抽象"], [/入位/g, "映射"], [/吞噬引擎/g, "方案分析"], [/试算/g, "预评估"],
  [/盲审丹/g, "盲审"], [/萃丹/g, "抽取模型"], [/主丹/g, "主模型"], [/读丹/g, "读取模型"], [/位丹/g, "映射模型"], [/丹方/g, "模型配置"],
  [/新生维/g, "新增指标"], [/第\s*(\d+)\s*阶(?=[\u4e00-\u9fff])/g, "v$1 "], [/第\s*(\d+)\s*阶/g, "v$1"], [/取 main\b/g, "取主模型那一稿"], [/火莲/g, "新增能力"], [/合炼/g, "全面提升"], [/并火/g, "无增益"],
];
export function plain(text: string): string {
  let s = text;
  for (const [re, to] of PLAIN) s = s.replace(re, to);
  return s;
}

// ------------------------------------------------------------ 状态

export type Tone = "ok" | "live" | "need" | "bad" | "off" | "";
export function stateOf(r: Pick<AnalysisRow, "step" | "waiting" | "mode">): { word: string; tone: Tone; at: string } {
  const step = r.step;
  if (r.waiting) {
    const n = GATE_N[r.waiting.gate];
    return r.waiting.submitted
      ? { word: `第 ${n} 次确认已提交`, tone: "live", at: "等分析接着做" }
      : { word: `待你确认 · 第 ${n} 次`, tone: "need", at: `第 ${n} 次确认` };
  }
  if (step === "done") return { word: r.mode === "dry_run" ? "报告已出" : "已交接", tone: "ok", at: "已完成" };
  if (step === "paused_budget") return { word: "预算用完，已暂停", tone: "need", at: "暂停" };
  if (step === "failed") return { word: "失败", tone: "bad", at: "失败" };
  if (step === "halted") return { word: "已叫停", tone: "off", at: "叫停" };
  const w = step && step in STEP_WORD ? STEP_WORD[step as keyof typeof STEP_WORD] : "排队";
  return { word: `${w}中`, tone: "live", at: w };
}

/** 十步进度条：每一格是 done / now / wait（确认点停着等你）/ 空。 */
export function stepper(step: AnStep | null, waiting: boolean, mode = "formal"): { key: string; word: string; gate: boolean; cls: "done" | "now" | "wait" | "skip" | "" }[] {
  const i = step === "done" ? STEP_ORDER.length : step ? STEP_ORDER.indexOf(step as (typeof STEP_ORDER)[number]) : -1;
  // 预评估一口气走完：三次确认与交接都不做，画成“跳过”，不画成做完
  const skipped = (k: string) => mode === "dry_run" && (k.startsWith("G") || k === "S6");
  return STEP_ORDER.map((k, j) => ({
    key: k,
    word: skipped(k) ? (k === "S6" ? "不交接" : "不停") : STEP_WORD[k],
    gate: k.startsWith("G"),
    cls: skipped(k) ? "skip" : j < i ? "done" : j === i ? (k.startsWith("G") && waiting ? "wait" : "now") : "",
  }));
}

/** 一次确认里你定了什么，一句话（过程栏与完成页用）。 */
export function decisionLine(dec: AnDecision): string {
  const ids = (xs: (string | { candidate: string; why?: string })[] | undefined) =>
    (xs ?? []).map((x) => (typeof x === "string" ? x : x.why ? `${x.candidate}（${x.why}）` : x.candidate)).join("、");
  const out: string[] = [];
  if (dec.gate === "G1") out.push(`选 ${ids(dec.pick) || "—"}`);
  if (dec.gate === "G2") out.push(`确认 ${ids(dec.confirm) || "—"}`);
  if (dec.gate === "G3") out.push(`交实现线 ${ids(dec.to_implementation) || "无"}`);
  if (dec.hold?.length) out.push(`搁置 ${ids(dec.hold)}`);
  if (dec.exclude?.length) out.push(`排除 ${ids(dec.exclude)}`);
  if (dec.back?.length) out.push(`退回 ${ids(dec.back)}`);
  if (dec.drop?.length) out.push(`放弃 ${ids(dec.drop)}`);
  if (dec.edit?.length) out.push(`改了 ${dec.edit.length} 处`);
  if (dec.gate === "G3" && dec.library_import) out.push("报告存入资料库");
  if (dec.note) out.push(`备注：${dec.note}`);
  return plain(out.join("；"));
}

/** 预算三段（发现、抽象、映射）的已花与软上限；整题上限由引擎 engine.json 给出。 */
export function stages(d: Pick<AnalysisDetail, "spent" | "budget_usd_milli" | "stage_share">): { key: string; word: string; spent: number; cap: number }[] {
  return Object.entries(d.stage_share).map(([k, share]) => ({
    key: k, word: STAGE_WORD[k] ?? k, spent: d.spent.by_step[k] ?? 0, cap: Math.round(d.budget_usd_milli * share),
  }));
}

/** 列表第一句做标题：原话的第一句（句号、问号、换行为界）。 */
export function titleOf(statement: string): string {
  const s = statement.trim().split(/[。！？\n]/)[0] ?? "";
  return s || "（没有写原话）";
}

/** 优先级的拆项一行：V 价值 · C 置信 · D 难度 · R 风险。 */
export const parts = (c: AnCandidate) => `V${fmt(c.value)} · C${c.confidence.toFixed(1)} · D${c.difficulty} · ${c.risk}`;
export const fmt = (x: number) => (Number.isInteger(x) ? String(x) : x.toFixed(1));

// ------------------------------------------------------------ 第 1 次确认的决定块

export type G1Choice = {
  /** 勾选的候选（不含排除的）。 */
  pick: string[];
  /** 排除的候选与理由（理由必填）。 */
  exclude: Record<string, string>;
  /** 改过的标题。 */
  title: Record<string, string>;
  note: string;
};

/** 理由、标题、备注里会打断解析的字符换掉：换行、分号（排除的分隔符）、括号（理由的界）。 */
const clean = (s: string) => s.replace(/[\r\n]+/g, " ").replace(/[；;]/g, "，").replace(/[（(]/g, "〔").replace(/[）)]/g, "〕").trim();
const cleanLine = (s: string) => s.replace(/[\r\n]+/g, " ").trim();

/** 照引擎 decision.render 的顺序生成：选、排除、改、备注（09 §2.4）。候选按清单顺序。 */
export function g1Block(order: string[], c: G1Choice): string {
  const lines = ["【决定 v1】闸点 1"];
  const ex = order.filter((id) => id in c.exclude);
  const pick = order.filter((id) => c.pick.includes(id) && !(id in c.exclude));
  lines.push(`选：${pick.length ? pick.join("，") : "无"}`);
  if (ex.length) lines.push(`排除：${ex.map((id) => `${id}（${clean(c.exclude[id]) || "未写理由"}）`).join("，")}`);
  for (const id of order) {
    const t = c.title[id];
    if (t !== undefined && cleanLine(t)) lines.push(`改：${id}.title = ${cleanLine(t)}`);
  }
  if (c.note.trim()) lines.push(`备注：${cleanLine(c.note)}`);
  return lines.join("\n");
}

/** 提交前还差什么（按钮旁直接写出来，不让人提交了再被拒）。 */
export function g1Problems(order: string[], c: G1Choice): string[] {
  const out: string[] = [];
  const pick = order.filter((id) => c.pick.includes(id) && !(id in c.exclude));
  if (pick.length === 0) out.push("至少选一个候选");
  for (const id of order) if (id in c.exclude && !clean(c.exclude[id])) out.push(`${id} 的排除理由没写`);
  for (const id of order) if (c.title[id] !== undefined && !cleanLine(c.title[id])) out.push(`${id} 的新标题是空的`);
  return out;
}

/** 追加预算：输入的是美元，交给服务端的是千分之一美元；空串即 0，非法返回 null。 */
export function budgetAdd(input: string): number | null {
  const t = input.trim();
  if (!t) return 0;
  if (!/^\d+(\.\d{1,3})?$/.test(t)) return null;
  const m = Math.round(Number(t) * 1000);
  return m <= 100_000 ? m : null;
}

// ------------------------------------------------------------ 第 2 次确认的决定块（界面二期 U2）

/** 核心机制里几种枚举的常规说法（engine-ui §4.2）。 */
export const HOLDS_WORD: Record<string, { word: string; tone: Tone }> = {
  yes: { word: "成立", tone: "ok" }, partial: { word: "部分成立", tone: "need" }, no: { word: "不成立", tone: "bad" },
};
export const COST_KIND_WORD: Record<string, string> = {
  latency: "延迟", storage: "存储", security: "安全", complexity: "复杂度", auditability: "可审计性", spend: "花费", human_attention: "人的注意力",
};
export const COST_HERE_WORD: Record<string, string> = {
  already_paid_by_kernel: "内核已经付过", would_pay: "我们要付", avoided_by_fusion: "融合后避开", not_applicable: "这里不适用",
};
export const OVERLAP_WORD: Record<string, string> = { duplicate: "重复", partial: "部分重叠", complement: "互补" };
export const CONFLICT_KIND_WORD: Record<string, string> = { kernel: "内核", semantic: "语义", parametric: "参数" };
/** 内核五项（01 §2）的常规说法：冲突与代价里出现的 T1–T5。 */
export const KERNEL_WORD: Record<string, string> = { T1: "独立判定", T2: "唯一出口与授权", T3: "预算硬顶", T4: "事件账", T5: "证据分级" };
export const kernelName = (ref: string) => (KERNEL_WORD[ref] ? `内核·${KERNEL_WORD[ref]}` : moduleName(ref));

/** 内核的追问上限（graph FOLLOW_UP_MAX）：引擎接进内核以后，决定块按追问交过去，原文不能超过它。 */
export const DECISION_MAX_CHARS = 2000;

export type G2Fate = "confirm" | "back" | "drop";
export const FATE_WORD: Record<G2Fate, string> = { confirm: "确认", back: "退回重做", drop: "放弃" };
export type G2Choice = {
  /** 每个选中的候选一种去向。 */
  fate: Record<string, G2Fate>;
  /** 退回或放弃的理由（必填，记进这次确认的备注）。 */
  why: Record<string, string>;
  /** 改过的句子：`C1.essence.mechanism.0.transform` → 新句子。只有确认的候选会提交。 */
  edit: Record<string, string>;
  /** 整个退回第 1 次确认（重新挑候选）；这时不再逐个定。 */
  toG1: boolean;
  toG1Why: string;
  note: string;
};
export const emptyG2 = (): G2Choice => ({ fate: {}, why: {}, edit: {}, toG1: false, toG1Why: "", note: "" });

/** 核心机制里可以改的一句：相对核心机制的路径、叫什么、最多几个字。只列已有的文字栏（引擎 cuiyi.apply_edit 只改已有的字符串）。 */
export type EssenceField = { path: string; label: string; max: number };
const S = 300;
export function essenceFields(m: Record<string, unknown>): EssenceField[] {
  const out: EssenceField[] = [];
  const arr = (k: string) => (Array.isArray(m[k]) ? (m[k] as Record<string, unknown>[]) : []);
  const add = (path: string, label: string, max: number, v: unknown) => { if (typeof v === "string") out.push({ path, label, max }); };
  add("statement", "一句话", 80, m.statement);
  arr("mechanism").forEach((s, i) => {
    for (const [k, label, max] of [["trigger", "当", 120], ["input", "输入", 120], ["transform", "做", 200], ["output", "输出", 120], ["invariant", "始终保证", 160]] as const) add(`mechanism.${i}.${k}`, `第 ${i + 1} 步·${label}`, max, s[k]);
  });
  arr("premises").forEach((p, i) => {
    for (const [k, label] of [["statement", "前提"], ["why", "理由"], ["replaced_by", "改用"]] as const) add(`premises.${i}.${k}`, `前提 ${i + 1}·${label}`, S, p[k]);
  });
  arr("costs").forEach((c, i) => add(`costs.${i}.cost`, `代价 ${i + 1}`, S, c.cost));
  arr("conflicts").forEach((c, i) => {
    for (const [k, label] of [["statement", "冲突"], ["how", "化解"]] as const) add(`conflicts.${i}.${k}`, `冲突 ${i + 1}·${label}`, S, c[k]);
  });
  const fusion = (m.fusion ?? {}) as Record<string, unknown>;
  add("fusion.statement", "融合假设", S, fusion.statement);
  (Array.isArray(fusion.emergent) ? (fusion.emergent as Record<string, unknown>[]) : []).forEach((x, i) => {
    for (const [k, label] of [["why_zero_B", "为什么基线做不到"], ["why_zero_A1", "为什么照搬也做不到"], ["how", "怎么量"]] as const) add(`fusion.emergent.${i}.${k}`, `新增指标 ${i + 1}·${label}`, S, x[k]);
  });
  arr("implementations").forEach((x, i) => add(`implementations.${i}.sketch`, `实现思路 ${i + 1}`, S, x.sketch));
  arr("split").forEach((x, i) => add(`split.${i}.part`, `拆出的部分 ${i + 1}`, S, x.part));
  return out;
}
/** `C1.essence.<path>`：决定块里“改”那一行的指针（引擎 cuiyi.pointer 认这个形状）。 */
export const editPointer = (cid: string, path: string) => `${cid}.essence.${path}`;

/** 照引擎 decision.render 的顺序生成：确认、改、退回、放弃、备注（一行）。候选按选中的顺序，改按每个候选的栏目顺序。 */
export function g2Block(ids: string[], c: G2Choice, fields: Record<string, EssenceField[]>): string {
  const lines = ["【决定 v1】闸点 2"];
  if (c.toG1) {
    lines.push("退回：闸点1");
    const note = [`退回第 1 次确认：${clean(c.toG1Why) || "未写理由"}`, cleanLine(c.note)].filter(Boolean).join("；");
    lines.push(`备注：${note}`);
    return lines.join("\n");
  }
  const of = (f: G2Fate) => ids.filter((id) => c.fate[id] === f);
  const list = (xs: string[]) => (xs.length ? xs.join("，") : "无");
  lines.push(`确认：${list(of("confirm"))}`);
  for (const id of of("confirm")) {
    for (const f of fields[id] ?? []) {
      const v = c.edit[editPointer(id, f.path)];
      if (v !== undefined && cleanLine(v)) lines.push(`改：${editPointer(id, f.path)} = ${cleanLine(v)}`);
    }
  }
  lines.push(`退回：${list(of("back"))}`);
  lines.push(`放弃：${list(of("drop"))}`);
  const note = [
    ...of("back").map((id) => `退回 ${id}：${clean(c.why[id] ?? "") || "未写理由"}`),
    ...of("drop").map((id) => `放弃 ${id}：${clean(c.why[id] ?? "") || "未写理由"}`),
    cleanLine(c.note),
  ].filter(Boolean);
  if (note.length) lines.push(`备注：${note.join("；")}`);
  return lines.join("\n");
}

/** 提交前还差什么。undistilled：提炼不出的候选与原因（不能确认）。 */
export function g2Problems(ids: string[], c: G2Choice, fields: Record<string, EssenceField[]>, undistilled: Record<string, string> = {}): string[] {
  if (c.toG1) return clean(c.toG1Why) ? [] : ["退回第 1 次确认的理由没写"];
  const out: string[] = [];
  for (const id of ids) {
    const f = c.fate[id];
    if (!f) out.push(`${id} 还没有决定`);
    else if (f === "confirm" && undistilled[id]) out.push(`${id} 提炼不出，不能确认：请退回重做或放弃`);
    else if (f !== "confirm" && !clean(c.why[id] ?? "")) out.push(`${id} 的${f === "back" ? "退回" : "放弃"}理由没写`);
    if (f === "confirm") {
      for (const fl of fields[id] ?? []) {
        const v = c.edit[editPointer(id, fl.path)];
        if (v === undefined) continue;
        if (!cleanLine(v)) out.push(`${id} 的“${fl.label}”改成了空的`);
        else if ([...cleanLine(v)].length > fl.max) out.push(`${id} 的“${fl.label}”超过 ${fl.max} 字`);
      }
    }
  }
  return out;
}

/** 一个候选改了几处（只数确认时会提交的）。 */
export const editsOf = (id: string, c: G2Choice) => Object.keys(c.edit).filter((p) => p.startsWith(`${id}.essence.`)).length;

/** 已提交的第 2 次确认 → 卡片上照原样显示（去向、改过的句子）。理由在备注里，不再拆回各个候选。 */
export function g2FromDecision(dec: AnDecision): G2Choice {
  const ids = (xs: AnDecision["back"]) => (xs ?? []).map((x) => (typeof x === "string" ? x : x.candidate));
  const c = emptyG2();
  if (ids(dec.back).some((x) => !x.startsWith("C"))) return { ...c, toG1: true, note: dec.note ?? "" };
  for (const id of dec.confirm ?? []) c.fate[id] = "confirm";
  for (const id of ids(dec.back)) c.fate[id] = "back";
  for (const id of ids(dec.drop)) c.fate[id] = "drop";
  for (const e of dec.edit ?? []) c.edit[e.pointer] = e.value;
  return { ...c, note: dec.note ?? "" };
}

// ------------------------------------------------------------ 第 3 次确认的决定块（界面二期 U3）

/** 每个进到映射的候选一种去向（engine-ui §4.3；重新映射是引擎 `_apply_g3` 认的“退回：Cn”）。 */
export type G3Fate = "impl" | "hold" | "exclude" | "back";
export const G3_FATE_WORD: Record<G3Fate, string> = { impl: "交实现线", hold: "搁置", exclude: "排除", back: "重新映射" };
export type G3Choice = {
  fate: Record<string, G3Fate>;
  /** 理由（交实现线以外都必填）：搁置、排除的写进各自那一行的括号；重新映射的并进备注（“退回”一行只认编号）。 */
  why: Record<string, string>;
  /** 把这次的分析报告以你的身份存进资料库（只作参考，不作依据；EN12）。 */
  library: boolean;
  /** 整个退回第 2 次确认（重新确认核心机制）；这时不再逐个定，也不存报告。 */
  toG2: boolean;
  toG2Why: string;
  note: string;
};
export const emptyG3 = (): G3Choice => ({ fate: {}, why: {}, library: false, toG2: false, toG2Why: "", note: "" });

/** 照引擎 decision.render 的顺序生成：交实现线、搁置、排除、存入资料库、退回、备注（一行）。候选按映射的顺序。 */
export function g3Block(ids: string[], c: G3Choice): string {
  const lines = ["【决定 v1】闸点 3"];
  if (c.toG2) {
    lines.push("退回：闸点2");
    const note = [`退回第 2 次确认：${clean(c.toG2Why) || "未写理由"}`, cleanLine(c.note)].filter(Boolean).join("；");
    lines.push(`备注：${note}`);
    return lines.join("\n");
  }
  const of = (f: G3Fate) => ids.filter((id) => c.fate[id] === f);
  const list = (xs: string[]) => (xs.length ? xs.join("，") : "无");
  const withWhy = (xs: string[]) => (xs.length ? xs.map((id) => `${id}（${clean(c.why[id] ?? "") || "未写理由"}）`).join("，") : "无");
  lines.push(`交实现线：${list(of("impl"))}`);
  lines.push(`搁置：${withWhy(of("hold"))}`);
  lines.push(`排除：${withWhy(of("exclude"))}`);
  lines.push(`存入资料库：${c.library ? "报告" : "无"}`);
  lines.push(`退回：${list(of("back"))}`);
  const note = [...of("back").map((id) => `重新映射 ${id}：${clean(c.why[id] ?? "") || "未写理由"}`), cleanLine(c.note)].filter(Boolean);
  if (note.length) lines.push(`备注：${note.join("；")}`);
  return lines.join("\n");
}

/** 提交前还差什么。held：集成顺序里挂起的候选与原因（不能直接交实现线）。 */
export function g3Problems(ids: string[], c: G3Choice, held: Record<string, string> = {}): string[] {
  if (c.toG2) return clean(c.toG2Why) ? [] : ["退回第 2 次确认的理由没写"];
  const out: string[] = [];
  for (const id of ids) {
    const f = c.fate[id];
    if (!f) out.push(`${id} 还没有决定`);
    else if (f === "impl" && held[id]) out.push(`${id} 在挂起（${held[id]}），不能直接交实现线：请搁置、排除或重新映射`);
    else if (f !== "impl" && !clean(c.why[id] ?? "")) out.push(`${id} 的${G3_FATE_WORD[f]}理由没写`);
  }
  return out;
}

/** 已提交的第 3 次确认 → 卡片上照原样显示。重新映射的理由在备注里，不再拆回各个候选。 */
export function g3FromDecision(dec: AnDecision): G3Choice {
  const c = emptyG3();
  const back = (dec.back ?? []).map((x) => (typeof x === "string" ? x : x.candidate));
  if (back.some((x) => !x.startsWith("C"))) return { ...c, toG2: true, note: dec.note ?? "" };
  for (const id of dec.to_implementation ?? []) c.fate[id] = "impl";
  for (const r of dec.hold ?? []) { c.fate[r.candidate] = "hold"; c.why[r.candidate] = r.why ?? ""; }
  for (const r of dec.exclude ?? []) { c.fate[r.candidate] = "exclude"; c.why[r.candidate] = r.why ?? ""; }
  for (const id of back) c.fate[id] = "back";
  return { ...c, library: !!dec.library_import, note: dec.note ?? "" };
}

/** 提交以后接下来怎样（engine-ui §4.3）：交实现线的按集成顺序排队，一次只交一个，前一个定论后再做下一个；
 * 搁置的若在集成顺序里等着交实现线的那个，交接时记为挂起、等它定论后做映射复核（与引擎交接同口径）；排除的进候选方案“已排除”。 */
export function g3Next(c: G3Choice, order: { candidate: string; position: number; waits_for?: string[] }[]): { candidate: string; fate: G3Fate; state: string }[] {
  if (c.toG2) return [];
  const row = (id: string) => order.find((o) => o.candidate === id);
  const pos = (id: string) => row(id)?.position ?? Number.MAX_SAFE_INTEGER;
  const of = (f: G3Fate) => Object.keys(c.fate).filter((id) => c.fate[id] === f).sort((a, b) => pos(a) - pos(b) || a.localeCompare(b));
  const impl = of("impl");
  return [
    ...impl.map((id, i) => ({ candidate: id, fate: "impl" as const, state: i === 0 ? "等实现线导入" : "排队：等前一个定论" })),
    ...of("hold").map((id) => {
      const waits = (row(id)?.waits_for ?? []).filter((w) => impl.includes(w) || w.startsWith("炼档"));
      return { candidate: id, fate: "hold" as const, state: waits.length ? `挂起：等 ${waits.join("、")} 定论后再看映射` : "搁置：候选方案里的状态不变" };
    }),
    ...of("exclude").map((id) => ({ candidate: id, fate: "exclude" as const, state: "候选方案里记为已排除" })),
  ];
}
