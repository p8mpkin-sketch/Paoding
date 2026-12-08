// 任务页“过程”的工作记录：把轨迹（model/trace.ts）排成一篇按时间读下来的记录。
// 纯函数，不依赖界面，也不写任何模型没说过的话：叙述就是会话活动里的自述原文，动作是工具调用，
// 要点与“卡住、重复”的标记都是从已有条目里数出来的，每一条都带着它数的是哪些条目（keys）。
//
// 段落怎么分：
//   一段 = 一次带自述的“步”（model/groups.ts 的 stepsOf：一次模型调用连同它带出来的东西），
//          连同它后面那些没有自述、只有动作的步——读起来就是“它说了一句，然后做了这些”。
//   人的操作（指导、批准、追问……）自己起一段；紧跟着的那一步若有自述，就并进同一段（读得出“你一说，它就改了”）。
//   会话起止、交付、判定是章节标题；其余事件（预算线、授权申请、告警、一轮结束……）各占一行。
//   一段的开头若没有自述（会话一上来就动手、或人的操作之后没解释就动手），这一段没有叙述行，标“这段没有说明”。
// 保证（tests/story.test.ts 的性质测试）：轨迹里的每一条恰好落在一个段落里——不丢、不重、不换序。
import type { ActCall, ActTurn } from "../api/activity-types";
import type { Step } from "./groups";
import { headline, sigParts, stepsOf } from "./groups";
import type { Entry, SessionGroup, Trace } from "./trace";
import { byHuman, commandOf, entryAtom, flagsOf, isExec } from "./trace";

export type MarkKind = "fail-streak" | "read-streak" | "silent";
/** 数出来的提示：n 是数到的次数，keys 是数的那些条目；name 是程序或工具名（fail-streak）。 */
export type Mark = { kind: MarkKind; n: number; keys: string[]; name?: string };

export type Para = {
  /** 稳定的键："p:" 加这一段第一条的 key。 */
  key: string;
  /** work：叙述加动作；event：单独一行的事件；chapter：章节标题（会话起止、交付、判定）。 */
  type: "work" | "event" | "chapter";
  lease: string | null;
  at: number;
  /** 这一段的全部条目，原次序。 */
  items: Entry[];
  /** 段首的人的操作（只有 work 段有）。 */
  human: Entry | null;
  says: Entry[];
  /** 思考与模型调用（收在动作行尾部）。 */
  heads: Entry[];
  calls: Entry[];
  /** 会话登记的文件等跟着动作走的事件。 */
  extras: Entry[];
  /** 这一段的各步（动作清单按它合并连续同类）。 */
  steps: Step<Entry>[];
  /** event / chapter 的那一条。 */
  entry: Entry | null;
  marks: Mark[];
  /** 会话结束或交付处的要点。 */
  points: Point[];
};

/** 要点：did 查了什么（动作的计数）；found 发现了什么（一条自述的首句）；delivered 交付与判定（事件）。 */
export type Point =
  | { kind: "did"; acts: ActSum[]; keys: string[] }
  | { kind: "found"; text: string; para: string; key: string }
  | { kind: "delivered"; entry: Entry };

export type Story = { paras: Para[]; byEntry: Map<string, string> };

/** 读文件、改文件的工具名（CLI 的工具名原样比对，不解释命令：exec 里的 cat、sed 不算）。 */
export const READ_TOOLS = new Set(["Read", "read_file", "View", "NotebookRead"]);
export const EDIT_TOOLS = new Set(["Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch", "str_replace_editor"]);
/** 同一签名连续失败到这么多次才提示；一个会话里连着读了超过这么多个文件而没有改任何文件才提示。 */
export const FAIL_STREAK = 3;
export const READ_STREAK = 10;

/** 动作的一类汇总：exec 执行命令、read 读文件、edit 改文件、tool 其它工具（name 是工具名）。 */
export type ActSum = { kind: "exec" | "read" | "edit" | "tool"; name?: string; n: number };

/** 动作按类计数：命令按次数，读、改文件按不同的路径数，其它工具按工具名分开数。 */
export function summarize(calls: readonly Entry[]): ActSum[] {
  let exec = 0;
  const read = new Set<string>(), edit = new Set<string>();
  const other = new Map<string, number>();
  for (const c of calls) {
    const tool = c.tool ?? "工具";
    if (isExec(c)) exec++;
    else if (READ_TOOLS.has(tool)) read.add(commandOf(c) ?? c.key);
    else if (EDIT_TOOLS.has(tool)) edit.add(commandOf(c) ?? c.key);
    else other.set(tool, (other.get(tool) ?? 0) + 1);
  }
  const out: ActSum[] = [];
  if (exec) out.push({ kind: "exec", n: exec });
  if (read.size) out.push({ kind: "read", n: read.size });
  if (edit.size) out.push({ kind: "edit", n: edit.size });
  for (const [name, n] of other) out.push({ kind: "tool", name, n });
  return out;
}

export function sumWord(s: ActSum): string {
  switch (s.kind) {
    case "exec": return `已执行 ${s.n} 条命令`;
    case "read": return `读了 ${s.n} 个文件`;
    case "edit": return `改了 ${s.n} 个文件`;
    default: return `${s.name} ${s.n} 次`;
  }
}

/** 一段里要在动作行上点出来的异常（#183 的标记，按条数）。 */
export type Trouble = { failed: string[]; gone: string[]; truncated: string[]; cut: string[]; refused: string[]; now: string[] };
export function troubleOf(p: Para): Trouble {
  const t: Trouble = { failed: [], gone: [], truncated: [], cut: [], refused: [], now: [] };
  for (const x of p.items) {
    if (x.kind === "call" && x.state === "now") t.now.push(x.key);
    for (const f of flagsOf(x)) {
      if (f === "failed" && x.kind === "call") t.failed.push(x.key);
      else if (f === "gone") t.gone.push(x.key);
      else if (f === "truncated") t.truncated.push(x.key);
      else if (f === "cut") t.cut.push(x.key);
      else if (f === "refused") t.refused.push(x.key);
    }
  }
  return t;
}

const CHAPTER = new Set(["session", "deliver", "judge"]);

function blank(type: Para["type"], first: Entry): Para {
  return { key: `p:${first.key}`, type, lease: first.lease ?? first.during, at: first.at, items: [], human: null, says: [], heads: [], calls: [], extras: [], steps: [], entry: null, marks: [], points: [] };
}

/** 把一串按次序的条目（一轮，或任务级的几条）排成段落。 */
function parasOf(entries: readonly Entry[]): Para[] {
  const out: Para[] = [];
  let cur: Para | null = null;
  /** 段首是人的操作、还没等到它后面的那一步。 */
  let awaiting = false;
  /** 只有思考或模型调用、既没说也没做的步：并进下一段；后面没有段就并进前一段。 */
  let pending: Entry[] = [];
  const add = (p: Para, s: Step<Entry>) => {
    p.items.push(...s.items); p.says.push(...s.says); p.heads.push(...s.head); p.calls.push(...s.calls); p.steps.push(s);
  };
  const open = (first: Entry): Para => {
    const p = blank("work", first);
    out.push(p);
    return p;
  };
  /** 等着的条目里夹着的登记文件仍算文件，其余算思考与模型调用；原来的先后不动。 */
  const takePending = (p: Para) => {
    for (const x of pending) { p.items.push(x); (x.kind === "file" ? p.extras : p.heads).push(x); }
    pending = [];
  };
  const flushPending = () => {
    if (!pending.length) return;
    const p: Para = cur ?? open(pending[0]);
    takePending(p);
    cur = p;
  };
  for (const s of stepsOf(entries, entryAtom)) {
    if (s.loose) {
      const x = s.items[0];
      if (byHuman(x)) {
        flushPending();
        cur = open(x);
        cur.human = x; cur.items.push(x);
        awaiting = true;
        continue;
      }
      // 会话登记的文件跟着前面的动作走，不另起一行
      if (x.kind === "file" && cur && !awaiting && x.lease !== null && x.lease === cur.lease) {
        // 前面还有没落段的思考：文件跟它们一起等，免得排到它们前头去
        if (pending.length) pending.push(x); else { cur.items.push(x); cur.extras.push(x); }
        continue;
      }
      flushPending();
      const p = blank(CHAPTER.has(x.kind) ? "chapter" : "event", x);
      p.entry = x; p.items.push(x);
      out.push(p);
      cur = null; awaiting = false;
      continue;
    }
    if (s.says.length === 0 && s.calls.length === 0) { pending.push(...s.items); continue; }
    const said = s.says.length > 0;
    let p: Para;
    if (cur && awaiting && said) p = cur;
    else if (cur && !awaiting && !said) p = cur;
    else p = open(pending[0] ?? s.items[0]);
    takePending(p);
    add(p, s);
    cur = p; awaiting = false;
  }
  flushPending();
  return out;
}

/** 一个会话里数“卡住、重复”：同一签名连续失败、连着读文件而不改。标记落在数到的那一段上。 */
function markSession(paras: Para[]) {
  const fails = new Map<string, string[]>();
  let reads: string[] = [];
  let marked = 0;
  const put = (p: Para, m: Mark) => {
    const i = p.marks.findIndex((o) => o.kind === m.kind && o.name === m.name);
    if (i >= 0) p.marks[i] = m; else p.marks.push(m);
  };
  for (const p of paras) {
    if (p.type !== "work") continue;
    const before = reads.length;
    for (const c of p.calls) {
      const tool = c.tool ?? "";
      const sig = entryAtom(c).sig ?? tool;
      if (c.state === "bad") {
        const run = [...(fails.get(sig) ?? []), c.key];
        fails.set(sig, run);
        if (run.length >= FAIL_STREAK) { const { tool: t, program } = sigParts(sig); put(p, { kind: "fail-streak", n: run.length, keys: run, name: program ?? t }); }
      } else if (c.state === "ok") fails.delete(sig);
      if (EDIT_TOOLS.has(tool)) { reads = []; marked = 0; }
      else if (READ_TOOLS.has(tool) && !isExec(c)) reads.push(c.key);
    }
    if (reads.length > READ_STREAK && reads.length > before && (marked === 0 || reads.length - marked >= READ_STREAK)) {
      put(p, { kind: "read-streak", n: reads.length, keys: [...reads] });
      marked = reads.length;
    }
  }
}

/** 会话结束处的要点：查了什么、发现了什么、交付了什么。没有对应数据的那一条不出现。 */
function pointsOf(g: SessionGroup, paras: Para[]): Point[] {
  const out: Point[] = [];
  const calls = paras.flatMap((p) => p.calls);
  if (calls.length) out.push({ kind: "did", acts: summarize(calls), keys: calls.map((c) => c.key) });
  const last = [...paras].reverse().find((p) => p.says.length > 0);
  if (last) {
    const say = last.says[last.says.length - 1];
    const text = headline(say.text, true);
    if (text) out.push({ kind: "found", text, para: last.key, key: say.key });
  }
  for (const x of g.entries) {
    if (x.kind === "deliver" && x.ev?.kind === "deliver") out.push({ kind: "delivered", entry: x });
    if (x.kind === "judge" && x.ev?.kind === "judge_verdict") out.push({ kind: "delivered", entry: x });
  }
  return out;
}

/** 整条轨迹排成工作记录。 */
export function storyOf(trace: Trace): Story {
  const paras: Para[] = [];
  let loose: Entry[] = [];
  const flushLoose = () => { if (loose.length) { paras.push(...parasOf(loose)); loose = []; } };
  for (const b of trace.blocks) {
    if (b.type === "entry") { loose.push(b.entry); continue; }
    flushLoose();
    const g = b.group;
    const mine: Para[] = [];
    for (const r of g.rounds) mine.push(...parasOf(r.entries));
    for (const p of mine) {
      if (p.type === "work" && !p.human && p.says.length === 0 && p.calls.length > 0) p.marks.push({ kind: "silent", n: p.calls.length, keys: p.calls.map((c) => c.key) });
    }
    markSession(mine);
    // 要点挂在会话结束的那个章节上；会话还没结束但已经交付过，挂在最后一次交付上
    const end = [...mine].reverse().find((p) => p.type === "chapter" && p.entry?.kind === "session" && p.entry.ev?.kind !== "lease" && p.entry.lease === g.lease);
    const dlv = [...mine].reverse().find((p) => p.type === "chapter" && p.entry?.ev?.kind === "deliver");
    const host = end ?? dlv;
    if (host) host.points = pointsOf(g, mine.slice(0, mine.indexOf(host) + 1));
    paras.push(...mine);
  }
  flushLoose();
  const byEntry = new Map<string, string>();
  for (const p of paras) for (const x of p.items) byEntry.set(x.key, p.key);
  return { paras, byEntry };
}

/** 段落在搜索里算不算命中：自述、命令、输出、事件文字里有这个词。 */
export function paraMatches(p: Para, q: string): boolean {
  const needle = q.trim().toLowerCase();
  if (!needle) return true;
  return p.items.some((x) => x.text.toLowerCase().includes(needle));
}

/** 顶上的进度带：正在动的那个会话（在途的主循环求解优先，其次子任务的求解；没有在途的就取最近的）、第几轮、正在做什么（最后一条自述的首句）。
 *  同时在跑的其余会话只给个数，点开才列；入账说明数的是这个会话的活动条目里已经登记进事件账的有几条。只取已有的字段。 */
export type Other = { lease: string; kind: string; key: string | null; target: string | null };
export type Progress = {
  lease: string | null; kind: string | null; active: boolean; round: number | null; doing: string | null; doingPara: string | null; now: string | null; model: string | null;
  /** 那个会话的目标（子任务的求解是 sp_<seq>）；没有为 null。 */
  target: string | null;
  /** 活动条目里已入账的条数与总条数；这个会话的活动不登记进事件账（或还没有活动）时为空。 */
  ledger: { done: number; total: number } | null;
  /** 同时在途的其余会话；key 是它开始那一条的键（用来跳到它的章节）。 */
  others: Other[];
};
export function progressOf(trace: Trace, story: Story): Progress {
  const live = trace.sessions.filter((s) => s.active);
  const back = [...live].reverse();
  // 主循环（不带目标的求解）优先：子任务（体质修炼 011）与它同时在跑时，进度带说主循环，子任务进“同时在跑的”
  const g = back.find((s) => s.kind === "solve" && !s.target) ?? back.find((s) => s.kind === "solve") ?? live[live.length - 1] ?? trace.sessions[trace.sessions.length - 1];
  if (!g) return { lease: null, kind: null, target: null, active: false, round: null, doing: null, doingPara: null, now: null, model: null, ledger: null, others: [] };
  const own = g.entries.filter((x) => x.lease === g.lease && x.item);
  const round = own.reduce((a, x) => Math.max(a, x.round), 0) || null;
  const say = [...own].reverse().find((x) => x.kind === "say");
  const now = [...own].reverse().find((x) => x.kind === "call" && x.state === "now");
  const model = g.model ?? ([...own].reverse().find((x) => x.kind === "turn")?.item as ActTurn | undefined)?.model ?? null;
  const tracked = own.filter((x) => x.anchored !== null && x.anchored !== undefined);
  const others = live.filter((s) => s.lease !== g.lease).map((s) => ({
    lease: s.lease, kind: s.kind, target: s.target,
    key: s.entries.find((x) => x.kind === "session" && x.lease === s.lease)?.key ?? null,
  }));
  return {
    lease: g.lease, kind: g.kind, target: g.target, active: g.active, round,
    doing: say ? headline(say.text, true) : null, doingPara: say ? story.byEntry.get(say.key) ?? null : null,
    now: now ? `${now.tool ?? ""} ${headline((now.item as ActCall | undefined)?.gist ?? "")}`.trim() : null, model,
    ledger: tracked.length ? { done: tracked.filter((x) => x.anchored === true).length, total: tracked.length } : null,
    others,
  };
}
