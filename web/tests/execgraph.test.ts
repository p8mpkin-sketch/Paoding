// 执行图的布局（model/execgraph.ts，纯函数）：单测与性质测试。
// 性质：随机轨迹下每条记录恰好落在一处（不丢不重、次序不变）；节点互不重叠、都在各自的框里；展开再收起回到原样。
import { describe, expect, it } from "vitest";
import type { ActItem } from "../src/api/activity-types";
import type { Event } from "../src/api/types";
import { defaultOpen, inView, layoutExec, liveNode, NODE_H, NODE_W, panInto, SKELETON_OVER, type XLayout } from "../src/model/execgraph";
import { buildTrace, type ActFeed, type Trace } from "../src/model/trace";
import { rng } from "./helpers";

type Actor = Partial<Event["actor"]>;
function maker() {
  let seq = 0;
  const events: Event[] = [];
  const ev = (kind: string, body: Record<string, unknown>, actor: Actor, ts: number): Event => {
    seq++;
    const e = { v: 1, seq, problem_id: "p", ts, actor: { kind: "sinan", id: "sinan", ...actor }, kind, body, idem_key: `k${seq}`, prev_hash: "", hash: "" } as unknown as Event;
    events.push(e);
    return e;
  };
  return { ev, events };
}
const HUMAN: Actor = { kind: "human", id: "me" };

/** 一条随机的轨迹：一到四个会话（有的重叠、有的在途），每个一到三轮，每轮若干步；中间夹着人的操作、授权申请、交付。 */
function randomTrace(seed: number): Trace {
  const r = rng(seed);
  const pick = <T,>(xs: readonly T[]): T => xs[Math.floor(r() * xs.length)];
  const { ev, events } = maker();
  const acts: Record<string, ActFeed> = {};
  let ts = 1000;
  ev("open_problem", { title: "t" }, HUMAN, ts);
  const nSess = 1 + Math.floor(r() * 4);
  for (let s = 0; s < nSess; s++) {
    ts += 500;
    const lease = ev("lease", { kind: pick(["solve", "verify", "review"]), holder: "sinan", ...(r() < 0.3 ? { target: "t1" } : {}) }, {}, ts);
    const L = `l_${lease.seq}`;
    const start = ts;
    const items: ActItem[] = [];
    let n = 0, t = 0;
    const live = s === nSess - 1 && r() < 0.5;
    const rounds = 1 + Math.floor(r() * 3);
    const tools = ["exec", "Read", "Edit", "Grep"];
    const cmds = ["cat a.py", "cat b.py", "sed -n 1p x", "python t.py", "ls"];
    for (let rd = 1; rd <= rounds; rd++) {
      const steps = Math.floor(r() * 14);
      let tool = pick(tools), cmd = pick(cmds);
      for (let i = 0; i < steps; i++) {
        if (r() < 0.35) { tool = pick(tools); cmd = pick(cmds); }   // 否则沿用上一步的：造出连续同类
        if (r() < 0.2) items.push({ n: ++n, round: rd, kind: "think", text: "想一想。再想一想。", t: (t += 50) });
        items.push({ n: ++n, round: rd, kind: "turn", model: "m", in: 100, out: 10, cache_read: 0, cache_write: 0, stop: r() < 0.05 ? "max_tokens" : "tool_use", t: (t += 50) });
        if (r() < 0.12) items.push({ n: ++n, round: rd, kind: "say", text: "说一句。", t: (t += 50) });
        const calls = r() < 0.1 ? 2 : r() < 0.08 ? 0 : 1;
        for (let c = 0; c < calls; c++) {
          const id = `c${L}_${n}`;
          items.push({ n: ++n, round: rd, kind: "call", tool, gist: tool === "exec" ? cmd : "f.py", id, t: (t += 50) });
          const lastCall = live && rd === rounds && i === steps - 1 && c === calls - 1;
          if (!lastCall && r() < 0.97) items.push({ n: ++n, round: rd, kind: "result", id, ok: r() < 0.9, gist: "out", size: 3, t: (t += 100 + Math.floor(r() * 900)) });
        }
        if (r() < 0.06) ev("hint", { text: "看这里" }, HUMAN, start + t + 1);
        if (r() < 0.04) ev("request_scope", { resource: "net", pattern: "x" }, { kind: "adapter", id: "a", session: L }, start + t + 2);
      }
      if (!live || rd < rounds) items.push({ n: ++n, round: rd, kind: "end", ok: r() < 0.9, turns: steps, gist: "done", t: (t += 50) });
    }
    acts[L] = { items, anchored: null, live, now: null };
    const overlap = r() < 0.3;
    if (!live) {
      const end = start + t + 100;
      ev("release", { lease: L, outcome: "done" }, {}, end);
      ts = overlap ? start + Math.floor(t / 2) : end;        // 下一个会话在这个结束之前就起：重叠
    } else ts = start + t;
    if (!overlap && r() < 0.3) ev("deliver", { summary: "交付" }, {}, (ts += 10));
  }
  events.sort((a, b) => a.ts - b.ts || a.seq - b.seq);
  return buildTrace(events, acts);
}

const hit = (a: { x: number; y: number; w: number; h: number }, b: { x: number; y: number; w: number; h: number }) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
const within = (a: { x: number; y: number; w: number; h: number }, b: { x: number; y: number; w: number; h: number }) => a.x >= b.x && a.y >= b.y && a.x + a.w <= b.x + b.w && a.y + a.h <= b.y + b.h;

function check(tr: Trace, g: XLayout, what: string) {
  // 每条记录恰好落在一处，且各会话里节点的条目按序接起来与轨迹的次序相同
  const placed = [...g.nodes.flatMap((n) => n.entries), ...g.boxes.flatMap((b) => b.entries)];
  expect(placed.length, `${what}：条数`).toBe(tr.entries.length);
  expect(new Set(placed.map((x) => x.key)).size, `${what}：不重`).toBe(tr.entries.length);
  expect(new Set(placed).size).toBe(new Set(tr.entries).size);
  for (const s of tr.sessions) {
    const inNodes = g.nodes.filter((n) => n.lease === s.lease).flatMap((n) => n.entries.map((x) => x.key));
    const own = g.boxes.find((b) => b.id === `b:${s.lease}`)!.entries.map((x) => x.key);
    expect(inNodes, `${what}：次序`).toEqual(s.entries.filter((x) => !own.includes(x.key)).map((x) => x.key));
  }
  // 节点两两不重叠；节点尺寸一致；都在画布里
  for (let i = 0; i < g.nodes.length; i++) {
    const a = g.nodes[i];
    expect([a.w, a.h]).toEqual([NODE_W, NODE_H]);
    expect(within(a, { x: 0, y: 0, w: g.width, h: g.height }), `${what}：节点在画布里`).toBe(true);
    for (let j = i + 1; j < g.nodes.length; j++) expect(hit(a, g.nodes[j]), `${what}：${a.id} 与 ${g.nodes[j].id} 重叠`).toBe(false);
  }
  // 会话里的节点在它的轮框里，轮框在会话框里；会话之外的节点不压在任何框上
  const sess = g.boxes.filter((b) => b.type === "session");
  const rounds = g.boxes.filter((b) => b.type === "round");
  for (const n of g.nodes) {
    if (n.lease === null) { for (const b of sess) expect(hit(n, b), `${what}：${n.id} 压在会话框上`).toBe(false); continue; }
    const rb = rounds.find((b) => b.lease === n.lease && b.round === n.round)!;
    expect(rb, `${what}：${n.id} 有轮框`).toBeDefined();
    expect(within(n, rb), `${what}：${n.id} 在轮框里`).toBe(true);
  }
  for (const rb of rounds) expect(within(rb, sess.find((b) => b.lease === rb.lease)!), `${what}：轮框在会话框里`).toBe(true);
  for (let i = 0; i < sess.length; i++) for (let j = i + 1; j < sess.length; j++) expect(hit(sess[i], sess[j]), `${what}：会话框重叠`).toBe(false);
  for (let i = 0; i < rounds.length; i++) for (let j = i + 1; j < rounds.length; j++) expect(hit(rounds[i], rounds[j]), `${what}：轮框重叠`).toBe(false);
  // 连线的坐标都是有限数
  for (const w of g.wires) expect(/NaN|Infinity|undefined/.test(w.d), `${what}：连线 ${w.d}`).toBe(false);
  expect(new Set(g.nodes.map((n) => n.id)).size).toBe(g.nodes.length);
}

describe("执行图的布局（性质）", () => {
  it("随机轨迹：每条记录恰好落在一处、次序不变；节点互不重叠、都在各自的框里——骨架、全部展开、随机展开三种状态都成立", () => {
    let runsSeen = 0, stacked = 0;
    for (let seed = 1; seed <= 300; seed++) {
      const tr = randomTrace(seed);
      const r = rng(seed * 7919);
      const aspect = 0.5 + r() * 2.5;
      const closed = layoutExec(tr, new Set(), aspect);
      check(tr, closed, `种子 ${seed} 骨架`);
      const all = layoutExec(tr, new Set(closed.runs), aspect);
      check(tr, all, `种子 ${seed} 全展开`);
      const some = new Set(closed.runs.filter(() => r() < 0.5));
      check(tr, layoutExec(tr, some, aspect), `种子 ${seed} 随机展开`);
      // 展开不改变“有哪些段”，全部展开后没有段节点，节点数就是 fullCount
      expect(all.runs).toEqual(closed.runs);
      expect(all.nodes.filter((n) => n.type === "run")).toHaveLength(0);
      expect(all.nodes.length).toBe(all.fullCount);
      expect(closed.fullCount).toBe(all.fullCount);
      expect(closed.nodes.filter((n) => n.type === "run").map((n) => n.id)).toEqual(closed.runs);
      runsSeen += closed.runs.length;
      const xs = closed.boxes.filter((b) => b.type === "session").map((b) => b.x);
      if (new Set(xs).size < xs.length) stacked++;
    }
    // 生成器确实造出了要测的形状：有段可并，有重叠的会话叠成一列
    expect(runsSeen).toBeGreaterThan(100);
    expect(stacked).toBeGreaterThan(10);
  });

  it("展开再收起回到原样；同样的输入得到同样的图", () => {
    for (let seed = 1; seed <= 120; seed++) {
      const tr = randomTrace(seed);
      const a = layoutExec(tr, new Set(), 1.7);
      const open = new Set<string>();
      const r = rng(seed);
      for (const k of a.runs) if (r() < 0.6) open.add(k);
      layoutExec(tr, open, 1.7);
      for (const k of [...open]) open.delete(k);
      expect(layoutExec(tr, open, 1.7)).toEqual(a);
      expect(layoutExec(tr, new Set(), 1.7)).toEqual(a);
      // 一段一段地展开又收起，每次收起都回到展开前
      for (const k of a.runs.slice(0, 3)) {
        const opened = layoutExec(tr, new Set([k]), 1.7, a.perRow);
        expect(opened.nodes.some((n) => n.id === k)).toBe(false);
        expect(opened.nodes.filter((n) => n.run === k && n.runHead)).toHaveLength(1);
        expect(layoutExec(tr, new Set(), 1.7, a.perRow)).toEqual(a);
      }
    }
  });

  it("在途的、出错的、人的操作永远单独成点，不藏在段里", () => {
    for (let seed = 1; seed <= 200; seed++) {
      const g = layoutExec(randomTrace(seed), new Set(), 1.6);
      for (const n of g.nodes.filter((x) => x.type === "run")) {
        expect(n.state).toBe("idle");
        expect(n.flags).toEqual([]);
        expect(n.calls.length).toBeGreaterThanOrEqual(3);
        expect(n.entries.every((x) => x.state !== "now" && x.state !== "bad" && x.state !== "gone" && x.kind !== "human")).toBe(true);
      }
    }
  });
});

describe("执行图的布局（单测）", () => {
  const big = (() => {
    const { ev, events } = maker();
    ev("open_problem", { title: "t" }, HUMAN, 1000);
    const lease = ev("lease", { kind: "solve", holder: "sinan" }, {}, 2000);
    const L = `l_${lease.seq}`;
    const items: ActItem[] = [];
    let n = 0;
    for (let i = 0; i < 60; i++) {
      items.push({ n: ++n, round: 1, kind: "turn", model: "m", in: 1, out: 1, cache_read: 0, cache_write: 0, stop: "tool_use", t: i * 100 });
      // 每十步换一个程序：六段，每段十次
      items.push({ n: ++n, round: 1, kind: "call", tool: "exec", gist: `prog${Math.floor(i / 10)} ${i}`, id: `c${i}`, t: i * 100 + 10 });
      if (i < 59) items.push({ n: ++n, round: 1, kind: "result", id: `c${i}`, ok: true, gist: "o", size: 1, t: i * 100 + 60 });
    }
    return { tr: buildTrace(events, { [L]: { items, anchored: null, live: true, now: null } }), L };
  })();

  it("六十步的一场会话：骨架是六个段加在途的一步与开题，而不是六十列", () => {
    const g = layoutExec(big.tr, new Set(), 1.8);
    expect(g.nodes.map((n) => n.type)).toEqual(["step", "run", "run", "run", "run", "run", "run", "step"]);
    expect(g.nodes[1]).toMatchObject({ id: `run:${big.L}#2`, sig: "exec:prog0", lease: big.L, round: 1, state: "idle", dur: 500 });
    expect(g.nodes[1].calls).toHaveLength(10);
    expect(g.nodes[6].calls).toHaveLength(9);                     // 最后一段少了在途的那一次
    expect(liveNode(g)).toMatchObject({ type: "step", state: "now" });
    expect(g.fullCount).toBe(61);
    expect(g.fullCount).toBeGreaterThan(SKELETON_OVER);
    expect(defaultOpen(g).size).toBe(0);                          // 多了，缺省只显示骨架
    expect(g.maxDur).toBe(500);
    expect(g.boxes.map((b) => b.type)).toEqual(["session", "round"]);
    expect(g.boxes[0].entries.map((x) => x.ev?.kind)).toEqual(["lease"]);
  });

  it("每行排几个跟着宽高比走：宽的窗口排得宽，高的窗口排得高；全部展开后整张图仍是二维的", () => {
    const all = new Set(layoutExec(big.tr, new Set(), 1).runs);
    const wide = layoutExec(big.tr, all, 3), tall = layoutExec(big.tr, all, 0.6);
    expect(wide.perRow).toBeGreaterThan(tall.perRow);
    expect(wide.width / wide.height).toBeGreaterThan(tall.width / tall.height);
    // 旧图是 61 列一条横带（宽高比几十比一）；现在与窗口的宽高比同一个量级
    for (const [g, a] of [[wide, 3], [tall, 0.6]] as const) {
      const ratio = g.width / g.height / a;
      expect(ratio).toBeGreaterThan(0.4);
      expect(ratio).toBeLessThan(2.5);
    }
    expect(new Set(wide.nodes.map((n) => n.y)).size).toBeGreaterThan(2);   // 换了行
    expect(wide.wires.some((w) => w.kind === "wrap")).toBe(true);
    // 指定每行个数时照做
    expect(layoutExec(big.tr, all, 3, 5).perRow).toBe(5);
    expect(new Set(layoutExec(big.tr, all, 3, 5).nodes.filter((n) => n.lease).map((n) => n.x)).size).toBe(5);
  });

  it("节点不多时缺省全部展开", () => {
    const { ev, events } = maker();
    const lease = ev("lease", { kind: "solve", holder: "sinan" }, {}, 1000);
    const L = `l_${lease.seq}`;
    const items: ActItem[] = [];
    let n = 0;
    for (let i = 0; i < 5; i++) {
      items.push({ n: ++n, round: 1, kind: "turn", model: "m", in: 1, out: 1, cache_read: 0, cache_write: 0, stop: "tool_use" });
      items.push({ n: ++n, round: 1, kind: "call", tool: "Read", gist: `f${i}`, id: `c${i}` });
      items.push({ n: ++n, round: 1, kind: "result", id: `c${i}`, ok: true, gist: "o", size: 1 });
    }
    const tr = buildTrace(events, { [L]: { items, anchored: null, live: false, now: null } });
    const g = layoutExec(tr, new Set(), 1.6);
    expect(g.nodes.map((x) => x.type)).toEqual(["run"]);
    expect(g.nodes[0].dur).toBeNull();                             // 回放没有用时
    expect([...defaultOpen(g)]).toEqual(g.runs);
    const open = layoutExec(tr, defaultOpen(g), 1.6);
    expect(open.nodes).toHaveLength(5);
    expect(open.nodes.map((x) => x.runHead)).toEqual([true, false, false, false, false]);
    expect(open.nodes.every((x) => x.run === g.runs[0] && x.runCalls === 5)).toBe(true);
  });

  it("空轨迹、坏的宽高比都不出错", () => {
    const empty = buildTrace([], {});
    for (const a of [1.6, 0, -1, NaN, Infinity]) {
      const g = layoutExec(empty, new Set(), a);
      expect(g.nodes).toEqual([]);
      expect(Number.isFinite(g.width) && Number.isFinite(g.height)).toBe(true);
    }
    expect(liveNode(layoutExec(empty, new Set(), 1))).toBeNull();
  });

  it("带进视野：已经看得见不动；在外面只平移到刚好看得见；比视口还大就对中", () => {
    const view = { x: 0, y: 0, w: 1000, h: 600 };
    expect(panInto(view, { x: 100, y: 100, w: 196, h: 48 })).toEqual({ dx: 0, dy: 0 });
    expect(panInto(view, { x: 900, y: 100, w: 196, h: 48 })).toEqual({ dx: 120, dy: 0 });
    expect(panInto(view, { x: -50, y: 700, w: 196, h: 48 })).toEqual({ dx: -74, dy: 172 });
    expect(panInto(view, { x: 0, y: 0, w: 2000, h: 48 }).dx).toBe(500);
    expect(inView(view, { x: 0, y: 0, w: 1000, h: 600 })).toBe(true);
    expect(inView(view, { x: 900, y: 100, w: 196, h: 48 })).toBe(false);
  });
});
