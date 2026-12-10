// 进度笔记与上下文接续（焚决 24 第 5 节）：会话登记的这两类记录，界面上怎么认、怎么说。
// 纯函数，不依赖界面。认：登记事件的 media_type；接续是第几次取登记时的幂等键（carry:<会话>:<n>）。
// 说：只排版记录里已有的栏，不推导、不补写；读不懂的回 null（界面退回显示原文）。
// 界面只用平常的词：记录里的栏名与内部的名字不上屏。
import type { Event } from "../api/types";

export const NOTE_MEDIA = "application/vnd.paoding.carry-note+json";
export const CARRY_MEDIA = "application/vnd.paoding.carry-package+json";

export type MemoRef =
  | { kind: "note"; id: string; hash: string }
  /** n：这个会话里第几次接续；0 是新起的会话接上之前的；认不出为 null。 */
  | { kind: "carry"; id: string; hash: string; n: number | null; lease: string | null };

type B = Record<string, unknown>;
const str = (x: unknown) => (typeof x === "string" ? x : "");
const int = (x: unknown) => (typeof x === "number" && Number.isFinite(x) ? Math.trunc(x) : 0);
const obj = (x: unknown): B | null => (x && typeof x === "object" && !Array.isArray(x) ? (x as B) : null);
const texts = (x: unknown): string[] => (Array.isArray(x) ? x.filter((t): t is string => typeof t === "string" && t.trim() !== "") : []);

/** 这种 media_type 在界面上叫什么；不是这两类为 null。 */
export function memoWord(mediaType: string): string | null {
  return mediaType === NOTE_MEDIA ? "进度笔记" : mediaType === CARRY_MEDIA ? "上下文接续" : null;
}

/** 一份登记记录是不是这两类（只认会话登记的）。 */
export const isMemo = (a: { class: string; media_type: string }): boolean => a.class === "authored" && memoWord(a.media_type) !== null;

/** 一条登记事件是不是进度笔记或接续记录。 */
export function memoOf(e: Event): MemoRef | null {
  if (e.kind !== "register_artifact") return null;
  const b = e.body as B;
  if (b.class !== "authored") return null;
  const id = `a_${e.seq}`, hash = str(b.hash);
  if (b.media_type === NOTE_MEDIA) return { kind: "note", id, hash };
  if (b.media_type !== CARRY_MEDIA) return null;
  const m = /^carry:(l_\d+):(\d+)(?:#|$)/.exec(e.idem_key ?? "");
  return { kind: "carry", id, hash, n: m ? Number(m[2]) : null, lease: m ? m[1] : null };
}

/** 不读正文就能说的那一句。 */
export function memoLine(m: MemoRef): string {
  if (m.kind === "note") return "记了一笔进度笔记";
  if (m.n === 0) return "接着之前的会话做，上下文已接续";
  return m.n === null ? "上下文已接续" : `上下文已接续（第 ${m.n} 次）`;
}

export type NoteState = "doing" | "done" | "dropped";
export const STATE_WORD: Record<NoteState, string> = { doing: "在做", done: "做完", dropped: "放下" };
const isState = (x: unknown): x is NoteState => x === "doing" || x === "done" || x === "dropped";

export type NoteFact = { fact: string; refs: string[]; why: string };
/** 一笔进度笔记。后三栏是“取最新”的：null 是这一笔没写（沿用之前的），空列表是这一笔把它清掉了。 */
export type Note = {
  item: string | null;
  state: NoteState | null;
  confirmed: NoteFact[];
  unverified: NoteFact[];
  ruledOut: string[];
  constraints: string[];
  inFlight: string[] | null;
  next: string[] | null;
  open: string[] | null;
};

/** 登记时系统写下的“为什么没核过”，换成界面上的说法（原话是写给模型看的）。 */
export function whyWord(why: string): string {
  return why.replace("没带留档编号", "没带依据的登记号").replace("属于别题", "属于别的任务").replace("只认执行留档", "只认执行记录").replaceAll("留档", "登记");
}

function facts(x: unknown): NoteFact[] {
  if (!Array.isArray(x)) return [];
  return x.flatMap((f) => {
    const o = obj(f);
    return o && str(o.fact).trim() ? [{ fact: str(o.fact), refs: texts(o.refs), why: whyWord(str(o.why)) }] : [];
  });
}
const latest = (o: B, k: string): string[] | null => (Array.isArray(o[k]) ? texts(o[k]) : null);

export function parseNote(text: string): Note | null {
  let o: B | null;
  try { o = obj(JSON.parse(text)); } catch { return null; }
  if (!o) return null;
  return {
    item: str(o.item) || null,
    state: isState(o.state) ? o.state : null,
    confirmed: facts(o.confirmed),
    unverified: facts(o.unverified),
    ruledOut: texts(o.ruled_out),
    constraints: texts(o.constraints),
    inFlight: latest(o, "in_flight"),
    next: latest(o, "next"),
    open: latest(o, "open"),
  };
}

/** 一笔笔记的短说明：哪个事项、到哪了、这一笔各记了几条。 */
export function noteBrief(n: Note): string {
  const parts: string[] = [];
  if (n.item) parts.push(`「${n.item}」${n.state ? STATE_WORD[n.state] : ""}`);
  else if (n.state) parts.push(STATE_WORD[n.state]);
  if (n.confirmed.length) parts.push(`确认 ${n.confirmed.length} 条`);
  if (n.unverified.length) parts.push(`没核实 ${n.unverified.length} 条`);
  if (n.ruledOut.length) parts.push(`排除 ${n.ruledOut.length} 条`);
  if (n.constraints.length) parts.push(`约束 ${n.constraints.length} 条`);
  if (n.next?.length) parts.push(`下一步：${n.next[0]}`);
  return parts.join(" · ");
}

/** tone：warn 是要人留意的一栏（没核实的说法、没装下的内容）。 */
export type MemoRow = { key: string; label: string; lines: { text: string; refs?: string[]; note?: string }[]; tone?: "warn"; empty?: string };

/** 一笔笔记点开后的各栏（只列这一笔写了的）。 */
export function noteRows(n: Note): MemoRow[] {
  const rows: MemoRow[] = [];
  const plain = (key: string, label: string, xs: string[] | null, cleared: string) => {
    if (xs === null) return;
    if (xs.length) rows.push({ key, label, lines: xs.map((text) => ({ text })) });
    else rows.push({ key, label, lines: [], empty: cleared });
  };
  if (n.confirmed.length) rows.push({ key: "confirmed", label: "已确认（依据核过）", lines: n.confirmed.map((f) => ({ text: f.fact, refs: f.refs })) });
  if (n.unverified.length) rows.push({ key: "unverified", label: "没核实的说法（不当事实用）", tone: "warn", lines: n.unverified.map((f) => ({ text: f.fact, refs: f.refs, note: f.why })) });
  if (n.ruledOut.length) rows.push({ key: "ruled_out", label: "排除了的做法", lines: n.ruledOut.map((text) => ({ text })) });
  if (n.constraints.length) rows.push({ key: "constraints", label: "要一直遵守的约束", lines: n.constraints.map((text) => ({ text })) });
  plain("in_flight", "正在进行的事", n.inFlight, "这一笔写明：没有正在进行的事了");
  plain("next", "下一步", n.next, "这一笔写明：没有下一步了");
  plain("open", "没解决的疑问", n.open, "这一笔写明：疑问都清了");
  return rows;
}

export type CarryKind = "topic" | "soft" | "hard" | "start";
export type Carry = {
  n: number;
  lease: string;
  kind: CarryKind | null;
  /** 换之前的上下文大小与当时的线（token）。 */
  tokens: number;
  line: number;
  /** 进度账里有没有笔记可带。 */
  hasNotes: boolean;
  current: string | null;
  items: { item: string; state: NoteState | null; notes: number }[];
  notes: number;
  calls: number;
  shown: { facts: number; activity: number; pairs: number };
  omitted: { key: string; n: number }[];
  chars: number;
  /** 新窗口开局拿到的那段话的原文。 */
  user: string;
};

const isKind = (x: unknown): x is CarryKind => x === "topic" || x === "soft" || x === "hard" || x === "start";

export function parseCarry(text: string): Carry | null {
  let o: B | null;
  try { o = obj(JSON.parse(text)); } catch { return null; }
  const c = o && obj(o.carried);
  if (!o || !c) return null;
  const trig = obj(o.trigger) ?? {};
  const shown = obj(c.shown) ?? {};
  const omitted = obj(c.omitted) ?? {};
  return {
    n: int(o.carry),
    lease: str(o.lease),
    kind: isKind(o.kind) ? o.kind : null,
    tokens: int(trig.tokens),
    line: int(trig.line),
    hasNotes: o.mode !== "mechanical",
    current: str(c.current) || null,
    items: (Array.isArray(c.items) ? c.items : []).flatMap((x) => {
      const it = obj(x);
      return it ? [{ item: str(it.item), state: isState(it.state) ? it.state : null, notes: int(it.notes) }] : [];
    }),
    notes: int(c.notes),
    calls: int(c.calls),
    shown: { facts: int(shown.facts), activity: int(shown.activity), pairs: int(shown.pairs) },
    omitted: Object.entries(omitted).flatMap(([key, n]) => (int(n) > 0 ? [{ key, n: int(n) }] : [])),
    chars: int(c.chars),
    user: str(o.user),
  };
}

/** 为什么换的。 */
export const CARRY_WHY: Record<CarryKind, string> = {
  topic: "一个事项收尾了，换到干净的上下文接着做下一个",
  soft: "上下文长了，记完一笔进度笔记后换的",
  hard: "上下文到了上限",
  start: "新起的会话，从之前的记录接着做",
};

const tok = (n: number) => (n >= 10_000 ? `${(n / 10_000).toFixed(1).replace(/\.0$/, "")} 万` : n.toLocaleString("en-US"));

/** 一次接续的短说明：为什么换、带了什么。 */
export function carryBrief(c: Carry): string {
  const parts: string[] = [];
  if (c.kind) parts.push(c.kind !== "start" && c.tokens > 0 ? `${CARRY_WHY[c.kind]}（当时约 ${tok(c.tokens)} token）` : CARRY_WHY[c.kind]);
  parts.push(c.hasNotes ? `带着 ${c.notes} 笔进度笔记、${c.calls} 次命令的记录` : `没有进度笔记可带，只带了系统记下的 ${c.calls} 次命令`);
  return parts.join(" · ");
}

/** 接续时没装下的各栏，界面上怎么叫。 */
const OMITTED_WORD: Record<string, string> = {
  constraints: "约束", confirmed: "当前事项已确认的", ruled_out: "排除了的做法", next: "下一步", in_flight: "正在进行的事", open: "没解决的疑问",
  unverified: "没核实的说法", activity: "最近的命令", pairs: "最后几次调用的原文", jobs: "后台任务", closed: "更早的各段", others: "别的事项的结论", workspace: "工作区的文件",
};

/** 一次接续点开后的各栏。 */
export function carryRows(c: Carry): MemoRow[] {
  const rows: MemoRow[] = [];
  const why = c.kind ? CARRY_WHY[c.kind] : "";
  const size = c.kind !== "start" && c.tokens > 0 ? `换之前上下文约 ${c.tokens.toLocaleString("en-US")} token${c.line > 0 ? `（线在 ${c.line.toLocaleString("en-US")}）` : ""}` : "";
  if (why || size) rows.push({ key: "why", label: "为什么换", lines: [why, size].filter(Boolean).map((text) => ({ text })) });
  rows.push({
    key: "carried", label: "带过去的",
    lines: [
      { text: c.hasNotes ? `${c.notes} 笔进度笔记归拢出的现状` : "没有进度笔记可带：只有系统记下的操作" },
      { text: `${c.calls} 次命令的记录（列出最近 ${c.shown.activity} 次${c.shown.pairs ? `，其中最后 ${c.shown.pairs} 次带原文` : ""}）` },
      ...(c.shown.facts ? [{ text: `当前事项已确认的 ${c.shown.facts} 条` }] : []),
      { text: `新上下文开局这一段共 ${c.chars.toLocaleString("en-US")} 字` },
    ],
  });
  if (c.items.length) {
    rows.push({
      key: "items", label: "当时的事项",
      lines: c.items.map((it) => ({ text: `${it.item || "（没起名）"}${it.state ? `：${STATE_WORD[it.state]}` : ""}`, note: `${it.notes} 笔笔记${it.item === c.current && c.current ? " · 停在这里" : ""}` })),
    });
  }
  if (c.omitted.length) {
    rows.push({
      key: "omitted", label: "没装下的（都读得回）", tone: "warn",
      lines: c.omitted.map((o) => ({ text: `${OMITTED_WORD[o.key] ?? o.key}：${o.n} 条` })),
    });
  }
  return rows;
}
