// 执行图的布局（纯函数）：会话是框，轮是框里的框，轮里的节点分三层：
//   「组」：连续的若干步并在一起（不管有没有自述），只用于这张图，骨架看的就是它；
//   「段」：model/groups.ts 的连续同类组（与执行轨迹同一个键、同一批成员）；
//   「步」：一次模型调用连同它发起的工具调用。
// 组展开是它里面的段与步，段展开是它的各步。一行排不下就换到下一行。
// 再往细一层：一步可以展开成一小列（节点变高），模型调用在上，它发起的工具调用与登记的文件叠在下面。
// 往粗一层：轮框、会话框可以各自收成一个带合计的节点。
// 输入轨迹、哪些组与段展开了、画布的宽高比；输出每个节点、每个框的坐标与连线的路径。
// 不依赖界面，不读时钟；同样的输入得到同样的图。
//
// 三层都用同一个排法（flow）：一行从左到右，放不下换行，行与行之间留出走折返线的空。
//   最外层：会话之外的事（开题、交付、判定、结题）与会话框排在一条主线上；时间上重叠的会话叠成一列。
//   会话框里：轮框。
//   轮框里：段与步。
// 每行排几个（perRow）由宽高比定：挑那个「适应窗口后节点最大」的。
//
// 组怎么分（coarse）：人的操作、在做、等批、交付、判定各自单独成点，并把组断开；
// 出错的步不断组：并进组里，组节点上标「出错 N」，展开才看到是哪几步——出错越多骨架越碎，碎得看不清的时候恰恰最需要看清；
// 只有一轮的最后一步出错（后面没有再接着做，没救回来）才单独成点。
// 两个断点之间连续的步并成一组，一组最多 GROUP_MAX 步，满了另起一组；只有一步的不成组。
// 从前往后贪心地分，所以轨迹往后长的时候，前面分好的组不变，只有最后一组在长。
//
// 每条轨迹条目恰好落在一处：某个节点的 entries，或某个会话框的 entries（会话的起止就是这个框本身）。
// tests/execgraph.test.ts 的性质测试看着这一条，以及节点互不重叠、都在各自的框里、展开再收起回到原样。
import { group, itemsOf, type Unit } from "./groups";
import { byHuman, entryAtom, flagsOf, type Entry, type Flag, type SessionGroup, type Trace } from "./trace";

/**
 * 一屏放得下、看得清的节点数。缺省显示哪一层由它定，从细到粗数过去，取第一个不超过它的：
 * 全部展开（每一步）的节点数不超过它，就全部展开；否则看「展开到步」（组展开、段收着）的节点数；
 * 再超过，就只显示骨架（组）。骨架本身的节点数不受它限制（组已经是最粗的一层）。
 */
export const SKELETON_OVER = 40;
/** 一组最多几步（段按它的步数算）。 */
export const GROUP_MAX = 12;

export const NODE_W = 184, NODE_H = 48;
/** 展开的一步里，每个工具调用、每个文件占一行的高度，以及这一列上下的留白。 */
export const DETAIL_ROW = 22, DETAIL_PAD = 8;
/** 展开状态里的键：步的细节是 "x:" 加步的 id；收起的框是 "fold:" 加框的 id。组与段直接用它们自己的键。 */
export const detailKey = (id: string): string => `x:${id}`;
export const foldKey = (boxId: string): string => `fold:${boxId}`;
const GAP_X = 16, GAP_Y = 24;
/** 轮框：四周留白与框头。 */
const R_PAD = 8, R_HEAD = 24;
/** 会话框：四周留白与框头。 */
const S_PAD = 10, S_HEAD = 32;
/** 叠在同一列的会话之间。 */
const STACK_GAP = 14;
/** 画布四周。 */
const MARGIN = 12;

export type XState = "now" | "bad" | "warn" | "you" | "need" | "done" | "end" | "idle";
export type XNode = {
  /** 组："g:" 加首个条目的 key；段：与执行轨迹同一个键（"run:" 加首个调用的 key）；步："s:" 加首个条目的 key。 */
  id: string;
  type: "group" | "run" | "step" | "fold";
  x: number; y: number; w: number; h: number;
  /** 这个节点里的全部条目，原次序。 */
  entries: Entry[];
  calls: Entry[];
  /** 段的签名；展开后的步带着它所属段的签名。 */
  sig: string | null;
  /** 展开的段里的一步：所属段的键；它是不是这一段的头一步（收起的把手放在头一步上）。 */
  run: string | null;
  runHead: boolean;
  /** 所属段一共几次调用（展开后的步用它写“收起这 N 次”）。 */
  runCalls: number;
  /** 展开的组里的节点：所属组的键；它是不是这一组的头一个（收起的把手放在头一个上）。 */
  group: string | null;
  groupHead: boolean;
  /** 组（或所属的组）一共几步。 */
  steps: number;
  /** 收着的组里有几步出错、收起的框里有几次调用出错（别的节点为 0；出错的步自己的状态就是出错）。 */
  fails: number;
  /** 这一步能不能展开成一小列（有工具调用或登记的文件）；展开了没有。展开的节点更高。 */
  expandable: boolean;
  detail: boolean;
  /** 收起的框：它代表的那个框的 id（"b:<lease>" 或 "b:<lease>#<n>"）。 */
  fold: string | null;
  state: XState;
  flags: Flag[];
  lease: string | null;
  round: number | null;
  /** 调用用时的合计（毫秒）；都没有用时为 null。 */
  dur: number | null;
};
export type XBox = {
  id: string;
  type: "session" | "round";
  x: number; y: number; w: number; h: number;
  lease: string;
  /** 轮框：第几轮（0 是没有轮次的会话事件，不画框线）。 */
  round: number | null;
  framed: boolean;
  /** 归在这个框本身的条目：会话的起止。 */
  entries: Entry[];
};
export type XWire = { id: string; d: string; kind: "seq" | "wrap" };
export type XLayout = {
  nodes: XNode[]; boxes: XBox[]; wires: XWire[];
  width: number; height: number;
  perRow: number;
  /** 图里所有的段（不论展开与否），按出现次序。 */
  runs: string[];
  /** 图里所有的组（不论展开与否），按出现次序。 */
  groups: string[];
  /** 可以收起的框（会话框、有框线的轮框）的 id，不论收没收，按出现次序。 */
  folds: string[];
  /** 三层各有多少个节点（定缺省、写工具栏用）：骨架（组都收着）、展开到步（组展开、段收着）、全部展开。 */
  skeletonCount: number;
  stepCount: number;
  fullCount: number;
  /** 节点里最长的用时（画用时条用）；没有用时为 0。 */
  maxDur: number;
};

type Rect = { x: number; y: number; w: number; h: number };
type Size = { w: number; h: number };
type Flow = { pos: Rect[]; rowOf: number[]; rows: { y: number; h: number }[]; w: number; h: number };

/** 一行从左到右，放不下换行。 */
function flow(sizes: readonly Size[], maxW: number, gapX: number, gapY: number): Flow {
  const pos: Rect[] = [];
  const rowOf: number[] = [];
  const rows: { y: number; h: number }[] = [];
  let x = 0, y = 0, rowH = 0, w = 0;
  for (const s of sizes) {
    if (x > 0 && x + s.w > maxW) { rows.push({ y, h: rowH }); y += rowH + gapY; x = 0; rowH = 0; }
    pos.push({ x, y, w: s.w, h: s.h });
    rowOf.push(rows.length);
    x += s.w + gapX;
    rowH = Math.max(rowH, s.h);
    w = Math.max(w, x - gapX);
  }
  if (sizes.length) rows.push({ y, h: rowH });
  return { pos, rowOf, rows, w, h: sizes.length ? y + rowH : 0 };
}

/** 一个排法里相邻两项之间的连线：同一行是一段横线，换行是一条折返线。坐标是绝对的。 */
function wiresOf(prefix: string, f: Flow, ox: number, oy: number, gapY: number): XWire[] {
  const out: XWire[] = [];
  for (let i = 0; i + 1 < f.pos.length; i++) {
    const a = f.pos[i], b = f.pos[i + 1];
    if (f.rowOf[i] === f.rowOf[i + 1]) {
      const y = oy + a.y + Math.min(NODE_H, a.h, b.h) / 2;
      out.push({ id: `${prefix}:${i}`, kind: "seq", d: `M${ox + a.x + a.w},${y}H${ox + b.x}` });
    } else {
      const row = f.rows[f.rowOf[i]];
      const mid = oy + row.y + row.h + gapY / 2;
      const ax = ox + a.x + a.w / 2, bx = ox + b.x + Math.min(b.w, NODE_W) / 2;
      out.push({ id: `${prefix}:${i}`, kind: "wrap", d: `M${ax},${oy + a.y + a.h}V${mid}H${bx}V${oy + b.y}` });
    }
  }
  return out;
}

function stateOf(entries: readonly Entry[], flags: readonly Flag[]): XState {
  if (entries.some((x) => x.state === "now")) return "now";
  if (flags.includes("failed") || flags.includes("gone") || flags.includes("abnormal")) return "bad";
  if (flags.includes("truncated") || flags.includes("cut") || flags.includes("refused")) return "warn";
  const x = entries[0];
  if (entries.length === 1 && x) {
    if (byHuman(x)) return "you";
    if (x.ev?.kind === "request_scope") return "need";
    if (x.kind === "deliver") return x.ev?.kind === "close_problem" ? "end" : "done";
  }
  return "idle";
}

type Draft = Omit<XNode, "x" | "y" | "w">;

/** 一步展开后列出的行：它发起的工具调用，以及跟着登记的文件。 */
export function detailRows(n: Pick<XNode, "entries" | "calls">): Entry[] {
  return n.entries.filter((x) => n.calls.includes(x) || x.kind === "file");
}

function draft(type: XNode["type"], id: string, entries: Entry[], calls: Entry[], sig: string | null, lease: string | null, round: number | null, run: string | null = null, runHead = false, runCalls = 0): Draft {
  const flags = [...new Set(entries.flatMap(flagsOf))];
  const timed = calls.filter((c) => c.dur !== null && c.dur !== undefined);
  const expandable = type === "step" && detailRows({ entries, calls }).length > 0;
  return { id, type, h: NODE_H, entries, calls, sig, run, runHead, runCalls, group: null, groupHead: false, steps: 0, fails: 0, expandable, detail: false, fold: null, state: stateOf(entries, flags), flags, lease, round, dur: timed.length ? timed.reduce((a, c) => a + (c.dur ?? 0), 0) : null };
}

/** 展开了细节的步：节点变高。 */
function withDetail(d: Draft, open: ReadonlySet<string>): Draft {
  if (!d.expandable || !open.has(detailKey(d.id))) return d;
  return { ...d, detail: true, h: NODE_H + DETAIL_PAD + detailRows(d).length * DETAIL_ROW };
}

const unitItems = (u: Unit<Entry>): Entry[] => (u.type === "run" ? u.run.items : itemsOf(u));
const unitCalls = (u: Unit<Entry>): Entry[] => (u.type === "run" ? u.run.calls : u.step.calls);
const unitSteps = (u: Unit<Entry>): number => (u.type === "run" ? u.run.steps.length : 1);

const unitState = (u: Unit<Entry>): XState => { const items = unitItems(u); return stateOf(items, [...new Set(items.flatMap(flagsOf))]); };
/** 一个单元里出错的步数。 */
const unitFails = (u: Unit<Entry>): number => (u.type === "run" ? u.run.steps.filter((st) => stateOf(st.items, [...new Set(st.items.flatMap(flagsOf))]) === "bad").length : unitState(u) === "bad" ? 1 : 0);

/**
 * 这个单元单独成点、并把组断开：人的操作、在做、等批、交付、判定、上下文接续；出错的只有排在最后（后面没有再接着做）才算。
 * last：它是不是这一串里的最后一个。
 */
function breaks(u: Unit<Entry>, last: boolean): boolean {
  const items = unitItems(u);
  if (items.some((x) => x.kind === "judge" || x.kind === "deliver" || x.kind === "carry" || byHuman(x))) return true;
  const st = unitState(u);
  if (st === "bad") return last;
  return st !== "idle" && st !== "warn";
}

/** 组的键。 */
export function groupKey(units: readonly Unit<Entry>[]): string {
  return `g:${unitItems(units[0])[0].key}`;
}

/** 一串单元分成组：返回的每一项是一组（两个以上的单元）或单独的一个单元。 */
export function coarse(units: readonly Unit<Entry>[]): Unit<Entry>[][] {
  const out: Unit<Entry>[][] = [];
  let buf: Unit<Entry>[] = [], n = 0;
  const flush = () => { if (buf.length) out.push(buf); buf = []; n = 0; };
  for (const [i, u] of units.entries()) {
    if (breaks(u, i === units.length - 1)) { flush(); out.push([u]); continue; }
    const k = unitSteps(u);
    if (buf.length && n + k > GROUP_MAX) flush();
    buf.push(u); n += k;
  }
  flush();
  return out;
}

/** 段的键：与过程列表一致。 */
export function runKey(u: Extract<Unit<Entry>, { type: "run" }>): string {
  return `run:${u.run.calls[0].key}`;
}

type Tally = { runs: string[]; groups: string[]; folds: string[]; skeleton: number; step: number; full: number };

/** 一串单元 → 节点：先分组；组收着是一个节点，展开是它里面的段与步。 */
function draftsOf(units: readonly Unit<Entry>[], open: ReadonlySet<string>, lease: string | null, round: number | null, tally: Tally): Draft[] {
  const out: Draft[] = [];
  for (const part of coarse(units)) {
    if (part.length < 2) { out.push(...unitDrafts(part, open, lease, round, tally)); tally.skeleton++; continue; }
    const key = groupKey(part);
    const steps = part.reduce((a, u) => a + unitSteps(u), 0);
    tally.groups.push(key);
    tally.skeleton++;
    // 不论展开与否都数一遍里面的段与步（三层的节点数与段的名单不随展开状态变）
    const inner = unitDrafts(part, open, lease, round, tally);
    if (!open.has(key)) {
      const d = draft("group", key, part.flatMap(unitItems), part.flatMap(unitCalls), null, lease, round);
      // 组本身不因为里面有出错的步就整个变红：出错的步数另记，画成角标
      const fails = part.reduce((a, u) => a + unitFails(u), 0);
      out.push({ ...d, steps, fails, state: d.state === "bad" ? "idle" : d.state });
      continue;
    }
    inner.forEach((d, i) => out.push({ ...d, group: key, groupHead: i === 0, steps }));
  }
  return out;
}

/** 一串单元 → 节点（段收着是一个节点，展开是它的各步）。 */
function unitDrafts(units: readonly Unit<Entry>[], open: ReadonlySet<string>, lease: string | null, round: number | null, tally: Tally): Draft[] {
  const { runs } = tally;
  const count = tally;
  const out: Draft[] = [];
  for (const u of units) {
    count.step++;
    if (u.type === "step") {
      const items = itemsOf(u);
      out.push(draft("step", `s:${items[0].key}`, items, u.step.calls, u.step.sig, lease, round));
      count.full++;
      continue;
    }
    const key = runKey(u);
    runs.push(key);
    count.full += u.run.steps.length;
    if (!open.has(key)) { out.push(draft("run", key, u.run.items, u.run.calls, u.run.sig, lease, round)); continue; }
    u.run.steps.forEach((s, i) => out.push(draft("step", `s:${s.items[0].key}`, s.items, s.calls, u.run.sig, lease, round, key, i === 0, u.run.calls.length)));
  }
  return out.map((d) => withDetail(d, open));
}

/** 收起的框那个节点：与组一样，里面有出错的不把它整个标成出错，出错的调用数另记在角标上。 */
function foldDraft(id: string, entries: Entry[], lease: string, round: number | null, box: string): Draft {
  const calls = entries.filter((x) => x.kind === "call");
  const d = draft("fold", id, entries, calls, null, lease, round);
  return { ...d, fold: box, fails: calls.filter((x) => x.state === "bad" || x.state === "gone").length, state: d.state === "bad" ? "idle" : d.state };
}

type RoundPlan = { n: number; framed: boolean; drafts: Draft[] };
type SessionPlan = { g: SessionGroup; own: Entry[]; rounds: RoundPlan[]; folded: Draft | null };
type TopPlan = { type: "node"; d: Draft } | { type: "stack"; sessions: SessionPlan[] };

function plan(trace: Trace, open: ReadonlySet<string>): { top: TopPlan[]; tally: Tally } {
  const tally: Tally = { runs: [], groups: [], folds: [], skeleton: 0, step: 0, full: 0 };
  const top: TopPlan[] = [];
  let stackEnd: number | null = 0;
  for (const b of trace.blocks) {
    if (b.type === "entry") {
      // 会话之外的事，一条一个节点（分组规则里它们本来就各自成步）
      for (const u of group([b.entry], entryAtom)) top.push(...draftsOf([u], open, null, null, tally).map((d) => ({ type: "node" as const, d })));
      continue;
    }
    const g = b.group;
    const own = g.entries.filter((x) => x.kind === "session" && x.lease === g.lease);
    const sid = `b:${g.lease}`;
    tally.folds.push(sid);
    const rounds: RoundPlan[] = g.rounds.map((r) => {
      const mine = r.entries.filter((x) => !(x.kind === "session" && x.lease === g.lease));
      // 不论收没收都排一遍里面的节点（各层的节点数、组与段的名单不随收起变）
      const drafts = draftsOf(group(mine, entryAtom), open, g.lease, r.n, tally);
      const rid = `${sid}#${r.n}`;
      if (r.n > 0 && drafts.length > 0) tally.folds.push(rid);
      if (r.n > 0 && drafts.length > 0 && open.has(foldKey(rid))) {
        return { n: r.n, framed: false, drafts: [foldDraft(`f:${g.lease}#${r.n}`, mine, g.lease, r.n, rid)] };
      }
      return { n: r.n, framed: r.n > 0, drafts };
    }).filter((r) => r.drafts.length > 0);
    const folded = open.has(foldKey(sid)) ? foldDraft(`f:${g.lease}`, g.entries, g.lease, null, sid) : null;
    const sp: SessionPlan = { g, own, rounds, folded };
    const last = top[top.length - 1];
    // 与上一个会话在时间上重叠（它还没结束这个就起了）：叠在同一列
    if (last?.type === "stack" && (stackEnd === null || g.start < stackEnd)) {
      last.sessions.push(sp);
      stackEnd = stackEnd === null || g.end === null ? null : Math.max(stackEnd, g.end);
    } else {
      top.push({ type: "stack", sessions: [sp] });
      stackEnd = g.end;
    }
  }
  return { top, tally };
}

function place(top: readonly TopPlan[], perRow: number, aspect: number): Pick<XLayout, "nodes" | "boxes" | "wires" | "width" | "height"> {
  const cell = perRow * NODE_W + (perRow - 1) * GAP_X;
  const nodeSize: Size = { w: NODE_W, h: NODE_H };

  // 自下而上量尺寸
  const measured = top.map((t) => {
    if (t.type === "node") return { t, size: { w: NODE_W, h: t.d.h }, sessions: [] as { sp: SessionPlan; size: Size; rf: Flow; rounds: { r: RoundPlan; size: Size; uf: Flow }[] }[] };
    const sessions = t.sessions.map((sp) => {
      if (sp.folded) return { sp, size: nodeSize, rf: flow([], 0, 0, 0), rounds: [] };
      const rounds = sp.rounds.map((r) => {
        const uf = flow(r.drafts.map((d) => ({ w: NODE_W, h: d.h })), cell, GAP_X, GAP_Y);
        const size = r.framed ? { w: uf.w + R_PAD * 2, h: uf.h + R_PAD * 2 + R_HEAD } : { w: uf.w, h: uf.h };
        return { r, size, uf };
      });
      const rf = flow(rounds.map((x) => x.size), cell + R_PAD * 2, GAP_X, GAP_Y);
      // 空会话（刚起、还没有第一步）也有一个看得见的框
      const size = { w: Math.max(rf.w, NODE_W) + S_PAD * 2, h: rf.h + S_PAD * 2 + S_HEAD };
      return { sp, size, rf, rounds };
    });
    const size = { w: Math.max(...sessions.map((s) => s.size.w)), h: sessions.reduce((a, s) => a + s.size.h, 0) + STACK_GAP * (sessions.length - 1) };
    return { t, size, sessions };
  });

  // 最外层：行宽取“面积配上宽高比”的那个宽度，但至少放得下最宽的一项
  const area = measured.reduce((a, m) => a + (m.size.w + GAP_X) * (m.size.h + GAP_Y), 0);
  const widest = Math.max(0, ...measured.map((m) => m.size.w));
  const tf = flow(measured.map((m) => m.size), Math.max(widest, Math.sqrt(area * aspect)), GAP_X, GAP_Y);

  const nodes: XNode[] = [];
  const boxes: XBox[] = [];
  const wires: XWire[] = wiresOf("top", tf, MARGIN, MARGIN, GAP_Y);
  measured.forEach((m, i) => {
    const p = tf.pos[i];
    const ox = MARGIN + p.x, oy = MARGIN + p.y;
    if (m.t.type === "node") { nodes.push({ ...m.t.d, x: ox, y: oy, w: NODE_W }); return; }
    let sy = oy;
    for (const s of m.sessions) {
      const lease = s.sp.g.lease;
      if (s.sp.folded) { nodes.push({ ...s.sp.folded, x: ox, y: sy, w: NODE_W }); sy += s.size.h + STACK_GAP; continue; }
      boxes.push({ id: `b:${lease}`, type: "session", x: ox, y: sy, w: s.size.w, h: s.size.h, lease, round: null, framed: true, entries: s.sp.own });
      const rx0 = ox + S_PAD, ry0 = sy + S_HEAD + S_PAD;
      wires.push(...wiresOf(`r:${lease}`, s.rf, rx0, ry0, GAP_Y));
      s.rounds.forEach((r, ri) => {
        const rp = s.rf.pos[ri];
        const bx = rx0 + rp.x, by = ry0 + rp.y;
        boxes.push({ id: `b:${lease}#${r.r.n}`, type: "round", x: bx, y: by, w: r.size.w, h: r.size.h, lease, round: r.r.n, framed: r.r.framed, entries: [] });
        const ux0 = bx + (r.r.framed ? R_PAD : 0), uy0 = by + (r.r.framed ? R_PAD + R_HEAD : 0);
        wires.push(...wiresOf(`u:${lease}#${r.r.n}`, r.uf, ux0, uy0, GAP_Y));
        r.r.drafts.forEach((d, di) => { const up = r.uf.pos[di]; nodes.push({ ...d, x: ux0 + up.x, y: uy0 + up.y, w: NODE_W }); });
      });
      sy += s.size.h + STACK_GAP;
    }
  });
  return { nodes, boxes, wires, width: tf.w + MARGIN * 2, height: tf.h + MARGIN * 2 };
}

/**
 * 排出整张图。open：展开状态（展开了的组与段的键、展开了细节的步的 detailKey、收起的框的 foldKey）；aspect：画布的宽高比（宽除以高）。
 * perRow 不给时自己挑：让整张图缩进这个宽高比的窗口后节点最大。
 */
export function layoutExec(trace: Trace, open: ReadonlySet<string>, aspect: number, perRow?: number): XLayout {
  const a = Number.isFinite(aspect) && aspect > 0 ? Math.min(Math.max(aspect, 0.3), 5) : 1.6;
  const { top, tally } = plan(trace, open);
  const longest = Math.max(1, ...top.flatMap((t) => (t.type === "stack" ? t.sessions.flatMap((s) => s.rounds.map((r) => r.drafts.length)) : [])));
  let k = perRow !== undefined ? Math.max(1, Math.floor(perRow)) : 1;
  let best = place(top, k, a);
  if (perRow === undefined) {
    let score = Math.max(best.width / a, best.height);
    for (let c = 2; c <= Math.min(longest, 48); c++) {
      const p = place(top, c, a);
      const s = Math.max(p.width / a, p.height);
      if (s <= score) { best = p; score = s; k = c; }
    }
  }
  const maxDur = Math.max(0, ...best.nodes.map((n) => n.dur ?? 0));
  return { ...best, perRow: k, runs: tally.runs, groups: tally.groups, folds: tally.folds, skeletonCount: tally.skeleton, stepCount: tally.step, fullCount: tally.full, maxDur };
}

/** 三层：骨架（组都收着）、展开到步（组展开、段收着）、全部展开。 */
export type Level = "skeleton" | "steps" | "full";
export function openAt(layout: Pick<XLayout, "runs" | "groups">, level: Level): Set<string> {
  return level === "skeleton" ? new Set() : level === "steps" ? new Set(layout.groups) : new Set([...layout.groups, ...layout.runs]);
}
/** 现在的展开状态正好是哪一层；都不是（用户零散地开过几个）为 null。 */
export function levelOf(layout: Pick<XLayout, "runs" | "groups">, open: ReadonlySet<string>): Level | null {
  const g = layout.groups.filter((k) => open.has(k)).length, r = layout.runs.filter((k) => open.has(k)).length;
  if (g === layout.groups.length && r === layout.runs.length) return "full";
  if (g === layout.groups.length && r === 0) return "steps";
  // 组收着的时候，里面的段开没开看不出来，不计
  if (g === 0) return "skeleton";
  return null;
}
/** 缺省显示哪一层：从细到粗，取第一个节点数不超过 SKELETON_OVER 的；都超过就是骨架。 */
export function defaultLevel(layout: Pick<XLayout, "stepCount" | "fullCount">): Level {
  return layout.fullCount <= SKELETON_OVER ? "full" : layout.stepCount <= SKELETON_OVER ? "steps" : "skeleton";
}
export function defaultOpen(layout: Pick<XLayout, "runs" | "groups" | "stepCount" | "fullCount">): Set<string> {
  return openAt(layout, defaultLevel(layout));
}

/** 在途的节点（跟到最新、边缘指示用）：最后一个状态是 now 的。 */
export function liveNode(layout: Pick<XLayout, "nodes">): XNode | null {
  for (let i = layout.nodes.length - 1; i >= 0; i--) if (layout.nodes[i].state === "now") return layout.nodes[i];
  return null;
}

/** 把一个矩形带进视野要平移多少（只平移，不缩放）；已经在视野里就是 0。view 是视口在图坐标里的矩形。 */
export function panInto(view: Rect, target: Rect, margin = 24): { dx: number; dy: number } {
  const axis = (v0: number, vLen: number, t0: number, tLen: number) => {
    if (tLen + margin * 2 >= vLen) return t0 + tLen / 2 - (v0 + vLen / 2);
    if (t0 - margin < v0) return t0 - margin - v0;
    if (t0 + tLen + margin > v0 + vLen) return t0 + tLen + margin - (v0 + vLen);
    return 0;
  };
  return { dx: axis(view.x, view.w, target.x, target.w), dy: axis(view.y, view.h, target.y, target.h) };
}

/** 矩形是否完全在视口里。 */
export function inView(view: Rect, r: Rect): boolean {
  return r.x >= view.x && r.y >= view.y && r.x + r.w <= view.x + view.w && r.y + r.h <= view.y + view.h;
}

/** 方向键走到哪个节点：左右按次序走；上下找上一行、下一行里横向最近的。 */
export function stepTo(nodes: readonly Pick<XNode, "id" | "x" | "y" | "w" | "h">[], from: string, key: "ArrowLeft" | "ArrowRight" | "ArrowUp" | "ArrowDown" | "Home" | "End"): string | null {
  const i = nodes.findIndex((n) => n.id === from);
  if (nodes.length === 0) return null;
  if (key === "Home") return nodes[0].id;
  if (key === "End") return nodes[nodes.length - 1].id;
  if (i < 0) return nodes[0].id;
  if (key === "ArrowLeft") return nodes[Math.max(0, i - 1)].id;
  if (key === "ArrowRight") return nodes[Math.min(nodes.length - 1, i + 1)].id;
  const a = nodes[i], cx = a.x + a.w / 2, up = key === "ArrowUp";
  // 先定行：那个方向上隔得最近的一行（同一行的节点高矮可能不同，差半个节点以内算同一行）；再在这一行里找横向最近的
  const cand = nodes.map((b) => ({ b, dy: up ? a.y - (b.y + b.h) : b.y - (a.y + a.h) })).filter((c) => c.dy >= 0);
  const near = Math.min(...cand.map((c) => c.dy));
  let best: { id: string } | null = null, score = Infinity;
  for (const { b, dy } of cand) {
    if (dy > near + NODE_H / 2) continue;
    const sc = Math.abs(b.x + b.w / 2 - cx);
    if (sc < score) { score = sc; best = b; }
  }
  return best?.id ?? a.id;
}
