// 执行图的布局（model/execgraph.ts，纯函数）：单测与性质测试。
// 性质：随机轨迹下每条记录恰好落在一处（不丢不重、次序不变）；节点互不重叠、都在各自的框里；展开再收起回到原样。
import { describe, expect, it } from "vitest";
import type { ActItem } from "../src/api/activity-types";
import type { Event } from "../src/api/types";
import { defaultLevel, defaultOpen, DETAIL_PAD, DETAIL_ROW, detailKey, detailRows, foldKey, GROUP_MAX, inView, layoutExec, levelOf, liveNode, NODE_H, NODE_W, openAt, panInto, SKELETON_OVER, stepTo, type XLayout } from "../src/model/execgraph";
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
  const { events, acts } = randomParts(seed);
  return buildTrace(events, acts);
}
function randomParts(seed: number): { events: Event[]; acts: Record<string, ActFeed> } {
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
  return { events, acts };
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
    // 收起的会话没有框：起止也在那个代表它的节点里
    const own = (g.boxes.find((b) => b.id === `b:${s.lease}`)?.entries ?? []).map((x) => x.key);
    expect(inNodes, `${what}：次序`).toEqual(s.entries.filter((x) => !own.includes(x.key)).map((x) => x.key));
  }
  // 节点两两不重叠；节点尺寸一致；都在画布里
  for (let i = 0; i < g.nodes.length; i++) {
    const a = g.nodes[i];
    expect([a.w, a.h]).toEqual([NODE_W, a.detail ? NODE_H + DETAIL_PAD + detailRows(a).length * DETAIL_ROW : NODE_H]);
    if (a.detail) expect(a.expandable && detailRows(a).length > 0).toBe(true);
    expect(within(a, { x: 0, y: 0, w: g.width, h: g.height }), `${what}：节点在画布里`).toBe(true);
    for (let j = i + 1; j < g.nodes.length; j++) expect(hit(a, g.nodes[j]), `${what}：${a.id} 与 ${g.nodes[j].id} 重叠`).toBe(false);
  }
  // 会话里的节点在它的轮框里，轮框在会话框里；会话之外的节点不压在任何框上
  const sess = g.boxes.filter((b) => b.type === "session");
  const rounds = g.boxes.filter((b) => b.type === "round");
  for (const n of g.nodes) {
    if (n.lease === null || n.fold === `b:${n.lease}`) { for (const b of sess) expect(hit(n, b), `${what}：${n.id} 压在会话框上`).toBe(false); continue; }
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
  it("随机轨迹：每条记录恰好落在一处、次序不变；节点互不重叠、都在各自的框里——骨架、展开到步、全部展开、随机展开四种状态都成立", () => {
    let runsSeen = 0, groupsSeen = 0, stacked = 0;
    for (let seed = 1; seed <= 300; seed++) {
      const tr = randomTrace(seed);
      const r = rng(seed * 7919);
      const aspect = 0.5 + r() * 2.5;
      const closed = layoutExec(tr, new Set(), aspect);
      check(tr, closed, `种子 ${seed} 骨架`);
      const steps = layoutExec(tr, openAt(closed, "steps"), aspect);
      check(tr, steps, `种子 ${seed} 展开到步`);
      const all = layoutExec(tr, openAt(closed, "full"), aspect);
      check(tr, all, `种子 ${seed} 全展开`);
      const some = new Set([...closed.groups, ...closed.runs].filter(() => r() < 0.5));
      check(tr, layoutExec(tr, some, aspect), `种子 ${seed} 随机展开`);
      // 展开不改变“有哪些组、哪些段”，也不改变三层各自的节点数
      for (const g of [steps, all]) {
        expect(g.runs).toEqual(closed.runs);
        expect(g.groups).toEqual(closed.groups);
        expect([g.skeletonCount, g.stepCount, g.fullCount]).toEqual([closed.skeletonCount, closed.stepCount, closed.fullCount]);
      }
      // 三层的节点数就是报出来的数；骨架最少，全部展开最多
      expect(closed.nodes.length).toBe(closed.skeletonCount);
      expect(steps.nodes.length).toBe(closed.stepCount);
      expect(all.nodes.length).toBe(closed.fullCount);
      expect(closed.skeletonCount).toBeLessThanOrEqual(closed.stepCount);
      expect(closed.stepCount).toBeLessThanOrEqual(closed.fullCount);
      // 骨架里组都收着；展开到步没有组节点、段都收着；全部展开只有步
      expect(closed.nodes.filter((n) => n.type === "group").map((n) => n.id)).toEqual(closed.groups);
      expect(steps.nodes.filter((n) => n.type === "group")).toHaveLength(0);
      expect(steps.nodes.filter((n) => n.type === "run").map((n) => n.id)).toEqual(closed.runs);
      expect(all.nodes.every((n) => n.type === "step")).toBe(true);
      // 展开的组：成员都带着组的键，恰好一个头，成员的步数加起来就是组的步数
      for (const k of closed.groups) {
        const whole = closed.nodes.find((n) => n.id === k)!;
        const members = all.nodes.filter((n) => n.group === k);
        expect(members.filter((n) => n.groupHead)).toHaveLength(1);
        expect(members.length).toBe(whole.steps);
        expect(members.flatMap((n) => n.entries.map((x) => x.key))).toEqual(whole.entries.map((x) => x.key));
      }
      expect(levelOf(closed, new Set())).toBe(closed.groups.length ? "skeleton" : closed.runs.length ? "steps" : "full");
      expect(levelOf(closed, openAt(closed, "full"))).toBe("full");
      runsSeen += closed.runs.length;
      groupsSeen += closed.groups.length;
      const xs = closed.boxes.filter((b) => b.type === "session").map((b) => b.x);
      if (new Set(xs).size < xs.length) stacked++;
    }
    // 生成器确实造出了要测的形状：有组、有段可并，有重叠的会话叠成一列
    expect(runsSeen).toBeGreaterThan(100);
    expect(groupsSeen).toBeGreaterThan(300);
    expect(stacked).toBeGreaterThan(10);
  });

  it("展开再收起回到原样；同样的输入得到同样的图", () => {
    for (let seed = 1; seed <= 120; seed++) {
      const tr = randomTrace(seed);
      const a = layoutExec(tr, new Set(), 1.7);
      const open = new Set<string>();
      const r = rng(seed);
      for (const k of [...a.groups, ...a.runs]) if (r() < 0.6) open.add(k);
      layoutExec(tr, open, 1.7);
      for (const k of [...open]) open.delete(k);
      expect(layoutExec(tr, open, 1.7)).toEqual(a);
      expect(layoutExec(tr, new Set(), 1.7)).toEqual(a);
      // 一组一组地展开又收起，每次收起都回到展开前
      for (const k of a.groups.slice(0, 3)) {
        const opened = layoutExec(tr, new Set([k]), 1.7, a.perRow);
        expect(opened.nodes.some((n) => n.id === k)).toBe(false);
        expect(opened.nodes.filter((n) => n.group === k && n.groupHead)).toHaveLength(1);
        expect(layoutExec(tr, new Set(), 1.7, a.perRow)).toEqual(a);
      }
      // 段也一样（在“展开到步”那一层上）
      const base = openAt(a, "steps"), b = layoutExec(tr, base, 1.7, a.perRow);
      for (const k of a.runs.slice(0, 3)) {
        const opened = layoutExec(tr, new Set([...base, k]), 1.7, a.perRow);
        expect(opened.nodes.some((n) => n.id === k)).toBe(false);
        expect(opened.nodes.filter((n) => n.run === k && n.runHead)).toHaveLength(1);
        expect(layoutExec(tr, base, 1.7, a.perRow)).toEqual(b);
      }
    }
  });

  it("在途的、人的操作、交付、判定永远单独成点，不藏在组里；出错的并在组里并数在角标上，只有一轮的最后一步出错才单独成点；段里没有出错的；一组不超过 GROUP_MAX 步、至少两个单元", () => {
    let folded = 0, alone = 0;
    for (let seed = 1; seed <= 200; seed++) {
      const tr = randomTrace(seed);
      const g = layoutExec(tr, new Set(), 1.6);
      const steps = layoutExec(tr, openAt(g, "full"), 1.6);
      for (const n of g.nodes.filter((x) => x.type === "group")) {
        expect(["idle", "warn"]).toContain(n.state);
        expect(n.steps).toBeGreaterThanOrEqual(2);
        expect(n.steps).toBeLessThanOrEqual(GROUP_MAX);
        expect(n.entries.every((x) => x.state !== "now" && x.kind !== "human" && x.kind !== "deliver" && x.kind !== "judge")).toBe(true);
        // 角标上的数 = 展开后这一组里出错的步数
        expect(n.fails, `${seed} ${n.id}`).toBe(steps.nodes.filter((x) => x.group === n.id && x.state === "bad").length);
        folded += n.fails;
      }
      // 别的节点不带这个数；骨架里单独成点的出错步，后面在同一轮里没有别的节点了
      g.nodes.forEach((n, i) => {
        if (n.type !== "group") expect(n.fails).toBe(0);
        if (n.type !== "group" && n.state === "bad" && n.lease) {
          alone++;
          const next = g.nodes[i + 1];
          // 要么它是这一轮的最后一个；要么它夹在断点之间，前后都没有能并的（紧跟着的是个单独成点的断点）
          const breaker = !!next && next.type !== "group" && (["now", "you", "need", "done", "end", "bad"].includes(next.state) || next.entries.some((x) => x.kind === "judge" || x.kind === "deliver" || x.kind === "human"));
          expect(!next || next.lease !== n.lease || next.round !== n.round || breaker, `${seed} ${n.id} 后面还有 ${next?.id}`).toBe(true);
        }
      });
      // 出错的步一个不少：并在组里的加上单独成点的，等于全部展开后出错的步数
      expect(g.nodes.reduce((a, n) => a + (n.type === "group" ? n.fails : n.state === "bad" ? 1 : 0), 0)).toBe(steps.nodes.filter((x) => x.state === "bad").length);
    }
    expect(folded).toBeGreaterThan(50);                              // 两种情形随机轨迹里都真的出现过
    expect(alone).toBeGreaterThan(5);
    for (let seed = 1; seed <= 200; seed++) {
      const tr = randomTrace(seed);
      const g = layoutExec(tr, new Set(), 1.6);
      for (const n of layoutExec(tr, openAt(g, "steps"), 1.6).nodes.filter((x) => x.type === "run")) {
        expect(n.state).toBe("idle");
        expect(n.flags).toEqual([]);
        expect(n.calls.length).toBeGreaterThanOrEqual(3);
        expect(n.entries.every((x) => x.state !== "now" && x.state !== "bad" && x.state !== "gone" && x.kind !== "human")).toBe(true);
      }
    }
  });

  it("步展开成一小列、框收成一个节点：随机地开与收，每条记录仍恰好落在一处，不重叠、都在框里；收回去回到原样", () => {
    let detailed = 0, foldedRounds = 0, foldedSessions = 0;
    for (let seed = 1; seed <= 200; seed++) {
      const tr = randomTrace(seed);
      const r = rng(seed * 104729);
      const aspect = 0.5 + r() * 2.5;
      const base = layoutExec(tr, new Set(), aspect);
      const full = layoutExec(tr, openAt(base, "full"), aspect);
      // 随机展开一些步的细节（在全部展开的图上，每一步都在）
      const some = new Set([...openAt(base, "full"), ...full.nodes.filter((n) => n.expandable && r() < 0.4).map((n) => detailKey(n.id))]);
      const g1 = layoutExec(tr, some, aspect);
      check(tr, g1, `种子 ${seed} 细节`);
      for (const n of g1.nodes) expect(n.detail, n.id).toBe(n.expandable && some.has(detailKey(n.id)));
      detailed += g1.nodes.filter((n) => n.detail).length;
      // 展开细节不改变有哪些节点、它们的次序与条目
      expect(g1.nodes.map((n) => [n.id, n.entries.length])).toEqual(full.nodes.map((n) => [n.id, n.entries.length]));
      // 随机收起一些框（骨架、全部展开两种底子上各来一次）
      for (const under of [new Set<string>(), some]) {
        const folds = new Set(base.folds.filter(() => r() < 0.35).map(foldKey));
        const g2 = layoutExec(tr, new Set([...under, ...folds]), aspect);
        check(tr, g2, `种子 ${seed} 收框`);
        expect(g2.folds).toEqual(base.folds);
        expect([g2.skeletonCount, g2.stepCount, g2.fullCount]).toEqual([base.skeletonCount, base.stepCount, base.fullCount]);
        for (const id of base.folds) {
          const node = g2.nodes.find((n) => n.fold === id), box = g2.boxes.find((b) => b.id === id);
          const sessionFolded = folds.has(foldKey(id.split("#")[0]));
          if (!id.includes("#")) {
            // 会话：收了就只有一个节点、没有框，节点里是这个会话的全部条目
            expect(!!node, id).toBe(folds.has(foldKey(id)));
            expect(!!box, id).toBe(!folds.has(foldKey(id)));
            if (node) { expect(node.entries.length).toBe(tr.sessions.find((x) => `b:${x.lease}` === id)!.entries.length); foldedSessions++; }
          } else if (!sessionFolded) {
            expect(!!node, id).toBe(folds.has(foldKey(id)));
            expect(box?.framed, id).toBe(!folds.has(foldKey(id)));
            if (node) foldedRounds++;
          } else expect(node).toBeUndefined();          // 会话已经收了，里面的轮不再单独出现
        }
        // 在做的、出错的不会因为收框而看不出来：代表它的节点带着那个状态
        for (const n of g2.nodes.filter((x) => x.fold)) {
          if (n.entries.some((x) => x.state === "now")) expect(n.state).toBe("now");
        }
        // 收回去：回到没收之前
        expect(layoutExec(tr, new Set([...under]), aspect)).toEqual(under.size ? g1 : base);
      }
    }
    expect(detailed).toBeGreaterThan(500);
    expect(foldedRounds).toBeGreaterThan(100);
    expect(foldedSessions).toBeGreaterThan(100);
  });

  it("轨迹往后长，前面分好的组不变（只有最后一组在长）", () => {
    for (let seed = 1; seed <= 60; seed++) {
      const { events, acts } = randomParts(seed);
      const full = layoutExec(buildTrace(events, acts), new Set(), 1.6);
      // 把每个会话的活动截短一截，当作“早一点的时刻”
      const cut: Record<string, ActFeed> = {};
      for (const [k, f] of Object.entries(acts)) cut[k] = { ...f, items: f.items.slice(0, Math.max(0, f.items.length - 7)) };
      const early = layoutExec(buildTrace(events, cut), new Set(), 1.6);
      for (const s of new Set(early.nodes.map((n) => n.lease))) {
        const a = early.nodes.filter((n) => n.lease === s && n.type === "group").map((n) => n.id);
        const b = full.nodes.filter((n) => n.lease === s && n.type === "group").map((n) => n.id);
        // 早先的组（除了每个会话里可能还在长、或被新来的出错断开的最后两个）后来都还在
        for (const k of a.slice(0, -2)) expect(b, `种子 ${seed}`).toContain(k);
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

  it("说一句、做一步交替的会话（没有连续同类可并）：骨架按组收，出错的那一步并在组里、数在角标上；缺省显示哪一层按节点数取", () => {
    const { ev, events } = maker();
    const lease = ev("lease", { kind: "solve", holder: "sinan" }, {}, 1000);
    const L = `l_${lease.seq}`;
    const items: ActItem[] = [];
    let n = 0;
    const tools = ["exec", "Read", "Edit"];
    for (let i = 0; i < 50; i++) {
      items.push({ n: ++n, round: 1, kind: "turn", model: "m", in: 1, out: 1, cache_read: 0, cache_write: 0, stop: "tool_use", t: i * 100 });
      items.push({ n: ++n, round: 1, kind: "say", text: `第 ${i} 句。后面还有话。`, t: i * 100 + 5 });
      items.push({ n: ++n, round: 1, kind: "call", tool: tools[i % 3], gist: `x${i}`, id: `c${i}`, t: i * 100 + 10 });
      items.push({ n: ++n, round: 1, kind: "result", id: `c${i}`, ok: i !== 20, gist: "o", size: 1, t: i * 100 + 60 });
    }
    const tr = buildTrace(events, { [L]: { items, anchored: null, live: false, now: null } });
    const g = layoutExec(tr, new Set(), 1.6);
    // 五十步、没有一段连续同类：展开到步是 50 个节点；骨架是 5 个组，出错的那一步（第 21 步）在第二组里
    expect([g.runs.length, g.stepCount, g.fullCount]).toEqual([0, 50, 50]);
    expect(g.nodes.map((x) => [x.type, x.steps, x.state, x.fails])).toEqual([["group", 12, "idle", 0], ["group", 12, "idle", 1], ["group", 12, "idle", 0], ["group", 12, "idle", 0], ["group", 2, "idle", 0]]);
    expect(g.skeletonCount).toBe(5);
    expect(g.nodes[0].id).toBe(g.groups[0]);
    expect(g.nodes[0].entries.find((x) => x.kind === "say")?.text).toContain("第 0 句");
    expect(defaultLevel(g)).toBe("skeleton");
    expect(defaultOpen(g).size).toBe(0);
    // 展开一组：它的十二步在原位，头一步带着收起的把手，别的组不动
    const one = layoutExec(tr, new Set([g.groups[0]]), 1.6);
    expect(one.nodes.filter((x) => x.group === g.groups[0]).map((x) => x.groupHead)).toEqual([true, ...Array<boolean>(11).fill(false)]);
    expect(one.nodes.filter((x) => x.type === "group").map((x) => x.id)).toEqual(g.groups.slice(1));
    // 四十步以内的：缺省展开到每一步
    const small = buildTrace(events, { [L]: { items: items.slice(0, 4 * 30), anchored: null, live: false, now: null } });
    const gs = layoutExec(small, new Set(), 1.6);
    expect([gs.stepCount, defaultLevel(gs)]).toEqual([30, "full"]);
    expect(layoutExec(small, defaultOpen(gs), 1.6).nodes.every((x) => x.type === "step")).toBe(true);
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

  it("方向键走图：左右按次序、到头不动；上下落在紧邻的那一行里横向最近的节点上，不跳行；Home、End 到头尾", () => {
    for (let seed = 1; seed <= 40; seed++) {
      const tr = randomTrace(seed);
      const base = layoutExec(tr, new Set(), 1.6);
      // 随机展开几步的调用：节点高矮不一，走法照样成立
      const r = rng(seed);
      const open = new Set([...openAt(base, "full"), ...layoutExec(tr, openAt(base, "full"), 1.6).nodes.filter((n) => n.expandable && r() < 0.3).map((n) => detailKey(n.id))]);
      const g = layoutExec(tr, open, 1.6);
      const ns = g.nodes;
      if (ns.length === 0) { expect(stepTo(ns, "x", "ArrowRight")).toBeNull(); continue; }
      expect(stepTo(ns, ns[0].id, "ArrowLeft")).toBe(ns[0].id);
      expect(stepTo(ns, ns[ns.length - 1].id, "ArrowRight")).toBe(ns[ns.length - 1].id);
      expect(stepTo(ns, ns[0].id, "End")).toBe(ns[ns.length - 1].id);
      expect(stepTo(ns, ns[ns.length - 1].id, "Home")).toBe(ns[0].id);
      expect(stepTo(ns, "不在图上", "ArrowDown")).toBe(ns[0].id);
      ns.forEach((a, i) => {
        if (i + 1 < ns.length) expect(stepTo(ns, a.id, "ArrowRight")).toBe(ns[i + 1].id);
        if (i > 0) expect(stepTo(ns, a.id, "ArrowLeft")).toBe(ns[i - 1].id);
        for (const key of ["ArrowDown", "ArrowUp"] as const) {
          const to = ns.find((n) => n.id === stepTo(ns, a.id, key))!;
          const gap = (b: typeof a) => (key === "ArrowDown" ? b.y - (a.y + a.h) : a.y - (b.y + b.h));
          const beyond = ns.filter((b) => gap(b) >= 0);
          if (beyond.length === 0) { expect(to.id, `${seed} ${a.id} ${key} 到头`).toBe(a.id); return; }
          // 落在那个方向上、而且没有哪个节点整个夹在两者之间（没跳行）
          expect(gap(to), `${seed} ${a.id} ${key}`).toBeGreaterThanOrEqual(0);
          expect(beyond.some((b) => gap(b) + b.h <= gap(to) - NODE_H / 2), `${seed} ${a.id} ${key} 跳行`).toBe(false);
          // 同一行里没有横向更近的
          const cx = (b: typeof a) => Math.abs(b.x + b.w / 2 - (a.x + a.w / 2));
          expect(beyond.filter((b) => Math.abs(gap(b) - gap(to)) < 1).every((b) => cx(b) >= cx(to)), `${seed} ${a.id} ${key} 最近`).toBe(true);
        }
      });
    }
  });
});
