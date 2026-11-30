// 执行图的布局（纯函数）：会话是框，轮是框里的框，轮里的节点是「段」（model/groups.ts 的连续同类组）或「步」，
// 一行排不下就换到下一行。输入轨迹、哪些段展开了、画布的宽高比；输出每个节点、每个框的坐标与连线的路径。
// 不依赖界面，不读时钟；同样的输入得到同样的图。
//
// 三层都用同一个排法（flow）：一行从左到右，放不下换行，行与行之间留出走折返线的空。
//   最外层：会话之外的事（开题、交付、判定、结题）与会话框排在一条主线上；时间上重叠的会话叠成一列。
//   会话框里：轮框。
//   轮框里：段与步。
// 每行排几个（perRow）由宽高比定：挑那个「适应窗口后节点最大」的。
//
// 每条轨迹条目恰好落在一处：某个节点的 entries，或某个会话框的 entries（会话的起止就是这个框本身）。
// tests/execgraph.test.ts 的性质测试看着这一条，以及节点互不重叠、都在各自的框里、展开再收起回到原样。
import { group, itemsOf, type Unit } from "./groups";
import { byHuman, entryAtom, flagsOf, type Entry, type Flag, type SessionGroup, type Trace } from "./trace";

/** 全部展开后的节点数不超过这个数，缺省就全部展开；多了缺省只显示骨架。 */
export const SKELETON_OVER = 40;

export const NODE_W = 196, NODE_H = 48;
const GAP_X = 22, GAP_Y = 30;
/** 轮框：四周留白与框头。 */
const R_PAD = 12, R_HEAD = 26;
/** 会话框：四周留白与框头。 */
const S_PAD = 14, S_HEAD = 34;
/** 叠在同一列的会话之间。 */
const STACK_GAP = 18;
/** 画布四周。 */
const MARGIN = 24;

export type XState = "now" | "bad" | "warn" | "you" | "need" | "done" | "end" | "idle";
export type XNode = {
  /** 段：与过程列表同一个键（"run:" 加首个调用的 key）；步："s:" 加首个条目的 key。 */
  id: string;
  type: "run" | "step";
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
  /** 全部展开时的节点数（定缺省用）。 */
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

type Draft = Omit<XNode, "x" | "y" | "w" | "h">;

function draft(type: XNode["type"], id: string, entries: Entry[], calls: Entry[], sig: string | null, lease: string | null, round: number | null, run: string | null = null, runHead = false, runCalls = 0): Draft {
  const flags = [...new Set(entries.flatMap(flagsOf))];
  const timed = calls.filter((c) => c.dur !== null && c.dur !== undefined);
  return { id, type, entries, calls, sig, run, runHead, runCalls, state: stateOf(entries, flags), flags, lease, round, dur: timed.length ? timed.reduce((a, c) => a + (c.dur ?? 0), 0) : null };
}

/** 段的键：与过程列表一致。 */
export function runKey(u: Extract<Unit<Entry>, { type: "run" }>): string {
  return `run:${u.run.calls[0].key}`;
}

/** 一串单元 → 节点（段收着是一个节点，展开是它的各步）。 */
function draftsOf(units: readonly Unit<Entry>[], open: ReadonlySet<string>, lease: string | null, round: number | null, runs: string[], count: { full: number }): Draft[] {
  const out: Draft[] = [];
  for (const u of units) {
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
  return out;
}

type RoundPlan = { n: number; framed: boolean; drafts: Draft[] };
type SessionPlan = { g: SessionGroup; own: Entry[]; rounds: RoundPlan[] };
type TopPlan = { type: "node"; d: Draft } | { type: "stack"; sessions: SessionPlan[] };

function plan(trace: Trace, open: ReadonlySet<string>): { top: TopPlan[]; runs: string[]; fullCount: number } {
  const runs: string[] = [];
  const count = { full: 0 };
  const top: TopPlan[] = [];
  let stackEnd: number | null = 0;
  for (const b of trace.blocks) {
    if (b.type === "entry") {
      // 会话之外的事，一条一个节点（分组规则里它们本来就各自成步）
      for (const u of group([b.entry], entryAtom)) top.push(...draftsOf([u], open, null, null, runs, count).map((d) => ({ type: "node" as const, d })));
      continue;
    }
    const g = b.group;
    const own = g.entries.filter((x) => x.kind === "session" && x.lease === g.lease);
    const rounds: RoundPlan[] = g.rounds.map((r) => ({
      n: r.n, framed: r.n > 0,
      drafts: draftsOf(group(r.entries.filter((x) => !(x.kind === "session" && x.lease === g.lease)), entryAtom), open, g.lease, r.n, runs, count),
    })).filter((r) => r.drafts.length > 0);
    const sp: SessionPlan = { g, own, rounds };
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
  return { top, runs, fullCount: count.full };
}

function place(top: readonly TopPlan[], perRow: number, aspect: number): Pick<XLayout, "nodes" | "boxes" | "wires" | "width" | "height"> {
  const cell = perRow * NODE_W + (perRow - 1) * GAP_X;
  const nodeSize: Size = { w: NODE_W, h: NODE_H };

  // 自下而上量尺寸
  const measured = top.map((t) => {
    if (t.type === "node") return { t, size: nodeSize, sessions: [] as { sp: SessionPlan; size: Size; rf: Flow; rounds: { r: RoundPlan; size: Size; uf: Flow }[] }[] };
    const sessions = t.sessions.map((sp) => {
      const rounds = sp.rounds.map((r) => {
        const uf = flow(r.drafts.map(() => nodeSize), cell, GAP_X, GAP_Y);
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
    if (m.t.type === "node") { nodes.push({ ...m.t.d, x: ox, y: oy, w: NODE_W, h: NODE_H }); return; }
    let sy = oy;
    for (const s of m.sessions) {
      const lease = s.sp.g.lease;
      boxes.push({ id: `b:${lease}`, type: "session", x: ox, y: sy, w: s.size.w, h: s.size.h, lease, round: null, framed: true, entries: s.sp.own });
      const rx0 = ox + S_PAD, ry0 = sy + S_HEAD + S_PAD;
      wires.push(...wiresOf(`r:${lease}`, s.rf, rx0, ry0, GAP_Y));
      s.rounds.forEach((r, ri) => {
        const rp = s.rf.pos[ri];
        const bx = rx0 + rp.x, by = ry0 + rp.y;
        boxes.push({ id: `b:${lease}#${r.r.n}`, type: "round", x: bx, y: by, w: r.size.w, h: r.size.h, lease, round: r.r.n, framed: r.r.framed, entries: [] });
        const ux0 = bx + (r.r.framed ? R_PAD : 0), uy0 = by + (r.r.framed ? R_PAD + R_HEAD : 0);
        wires.push(...wiresOf(`u:${lease}#${r.r.n}`, r.uf, ux0, uy0, GAP_Y));
        r.r.drafts.forEach((d, di) => { const up = r.uf.pos[di]; nodes.push({ ...d, x: ux0 + up.x, y: uy0 + up.y, w: NODE_W, h: NODE_H }); });
      });
      sy += s.size.h + STACK_GAP;
    }
  });
  return { nodes, boxes, wires, width: tf.w + MARGIN * 2, height: tf.h + MARGIN * 2 };
}

/**
 * 排出整张图。open：展开了的段（键）；aspect：画布的宽高比（宽除以高）。
 * perRow 不给时自己挑：让整张图缩进这个宽高比的窗口后节点最大。
 */
export function layoutExec(trace: Trace, open: ReadonlySet<string>, aspect: number, perRow?: number): XLayout {
  const a = Number.isFinite(aspect) && aspect > 0 ? Math.min(Math.max(aspect, 0.3), 5) : 1.6;
  const { top, runs, fullCount } = plan(trace, open);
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
  return { ...best, perRow: k, runs, fullCount, maxDur };
}

/** 缺省的展开状态：全部展开后不多就全部展开，多了只留骨架。 */
export function defaultOpen(layout: Pick<XLayout, "runs" | "fullCount">): Set<string> {
  return layout.fullCount <= SKELETON_OVER ? new Set(layout.runs) : new Set();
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
