// 骨架在真实任务的量级上有多大：按真题的结构造数据（不是真题的数据），量骨架节点数与 1280×720 铺满时适应窗口的倍数。
// 结构照 cz 2026-12-01 给的真题的数摆：114 次模型调用、80 次工具调用、失败 8 次、两个求解会话、一次追问；
// 标签是二三十个字符的命令与文件名；每个会话交付一次；会话外有开题、追问。
import { describe, expect, it } from "vitest";
import type { ActItem } from "../src/api/activity-types";
import type { Event } from "../src/api/types";
import { layoutExec, SKELETON_OVER, type XLayout } from "../src/model/execgraph";
import { buildTrace, type ActFeed, type Trace } from "../src/model/trace";
import { rng } from "./helpers";

const HUMAN = { kind: "human", id: "me" };
const CMDS: [string, string][] = [
  ["exec", "python -m pytest tests/test_dates.py -q"], ["exec", "python -m pytest tests/ -q -k 'tz or dst'"], ["exec", "python repro/tz_offset_roundtrip.py"],
  ["exec", "rg -n 'parse_date\\(' src/ tests/ --type py"], ["exec", "sed -n '120,180p' src/api/events.py"], ["exec", "git diff --stat -- src/ tests/"],
  ["exec", "cat tests/fixtures/dst_transitions.json"], ["exec", "ls -la src/jobs src/utils tests/fixtures"],
  ["Read", "src/jobs/reminder_scheduler.py"], ["Read", "src/api/handlers/events.py"], ["Read", "tests/test_reminder_events.py"],
  ["Edit", "src/utils/timezone_helpers.py"], ["Edit", "tests/test_dates_roundtrip.py"], ["Write", "tests/test_dst_transitions.py"], ["Grep", "fromisoformat|utcoffset|astimezone"],
];

export type Shape = {
  /** 每个求解会话：模型调用、工具调用、失败的次数。 */
  sessions: { turns: number; calls: number; fails: number }[];
  /** 最后一个会话还在途（没有交付）。 */
  live: boolean;
  /** 会话中途人的指导几条（都落在第一个会话里）。 */
  hints: number;
  /** 每个会话分几轮（每轮末尾有一条轮末记录，轮各有自己的框）。 */
  rounds: number;
  /** 一步沿用上一步的工具与程序的概率：造出连续同类（段）。 */
  repeat: number;
};

/** 按结构造一条轨迹：会话之间是追问；一段 = 一句自述（自己占一次模型调用）加它后面的几次工具调用（各占一次模型调用）。 */
export function scaled(seed: number, shape: Shape): Trace {
  const r = rng(seed);
  let seq = 0;
  const events: Event[] = [];
  const ev = (kind: string, body: Record<string, unknown>, actor: Record<string, unknown>, ts: number): Event => {
    seq++;
    const e = { v: 1, seq, problem_id: "p", ts, actor: { kind: "sinan", id: "sinan", ...actor }, kind, body, idem_key: `k${seq}`, prev_hash: "", hash: "" } as unknown as Event;
    events.push(e);
    return e;
  };
  const acts: Record<string, ActFeed> = {};
  let ts = 1000;
  ev("open_problem", { title: "把 parse_date 丢时区的问题修掉并补测试" }, HUMAN, ts);
  shape.sessions.forEach((s, si) => {
    const last = si === shape.sessions.length - 1;
    if (si > 0) ev("follow_up", { text: "夏令时那两条也修掉吧，不要留已知问题。" }, HUMAN, (ts += 50));
    const lease = ev("lease", { kind: "solve", holder: "sinan" }, {}, (ts += 50));
    const L = `l_${lease.seq}`, start = ts;
    const says = Math.max(1, s.turns - s.calls);
    // 每句自述后面跟几次调用：随机分
    const after = Array<number>(says).fill(0);
    for (let c = 0; c < s.calls; c++) after[Math.floor(r() * says)]++;
    const order = [...Array(s.calls).keys()].sort(() => r() - 0.5);
    const bad = new Set(order.slice(0, s.fails));
    const hintAt = new Set(si === 0 ? [...Array(shape.hints).keys()].map(() => Math.floor(r() * says)) : []);
    const items: ActItem[] = [];
    let n = 0, t = 0, c = 0, cmd = CMDS[0];
    const per = Math.ceil(says / shape.rounds);
    for (let i = 0; i < says; i++) {
      const round = 1 + Math.floor(i / per);
      if (hintAt.has(i)) ev("hint", { text: "夏令时那两条先别管，标成已知问题，先把落库的两处修对。" }, HUMAN, start + t + 1);
      items.push({ n: ++n, round, kind: "turn", model: "m", in: 5200, out: 180, cache_read: 0, cache_write: 0, stop: "end_turn", t: (t += 100) });
      items.push({ n: ++n, round, kind: "say", text: `第 ${i + 1} 段：先把这一处的调用方读全，再决定改哪里。后面还有话。`, t: (t += 10) });
      for (let j = 0; j < after[i]; j++, c++) {
        if (r() >= shape.repeat) cmd = CMDS[Math.floor(r() * CMDS.length)];
        const inFlight = last && shape.live && c === s.calls - 1;
        items.push({ n: ++n, round, kind: "turn", model: "m", in: 5400, out: 90, cache_read: 0, cache_write: 0, stop: "tool_use", t: (t += 100) });
        items.push({ n: ++n, round, kind: "call", tool: cmd[0], gist: cmd[1], id: `c${si}_${c}`, t: (t += 10) });
        if (!inFlight) items.push({ n: ++n, round, kind: "result", id: `c${si}_${c}`, ok: !bad.has(c), gist: bad.has(c) ? "FAILED tests/test_dates.py::test_dst - AssertionError" : "ok", size: 400, t: (t += 300) });
      }
      const roundEnds = i === says - 1 || 1 + Math.floor((i + 1) / per) !== round;
      if (roundEnds && !(last && shape.live && i === says - 1)) items.push({ n: ++n, round, kind: "end", ok: true, turns: per, gist: "这一轮说完了", t: (t += 50) });
    }
    const live = last && shape.live;
    acts[L] = { items, anchored: start, live, now: null };
    ts = start + t + 100;
    if (!live) {
      ev("deliver", { outcome: "partial", summary: "交付" }, { kind: "adapter", id: "a", session: L }, (ts += 10));
      ev("release", { lease: L, outcome: "done" }, {}, (ts += 10));
    }
  });
  events.sort((a, b) => a.ts - b.ts || a.seq - b.seq);
  return buildTrace(events, acts);
}

/** 1280×720 铺满时的画布（cz 量的是 1246×652）与适应窗口的上限。 */
const W = 1246, H = 652, FIT_MAX = 1.25;
export const fitZoom = (g: XLayout) => Math.min(W / g.width, H / g.height, FIT_MAX);
export function measure(shape: Shape, seeds = 20): { nodes: number[]; zoom: number[] } {
  const nodes: number[] = [], zoom: number[] = [];
  for (let seed = 1; seed <= seeds; seed++) {
    const tr = scaled(seed, shape);
    const g = layoutExec(tr, new Set(), W / H);
    nodes.push(g.skeletonCount); zoom.push(fitZoom(g));
  }
  return { nodes: nodes.sort((a, b) => a - b), zoom: zoom.sort((a, b) => a - b) };
}
const mid = (xs: number[]) => xs[Math.floor(xs.length / 2)];

// 真题：114 次模型调用、80 次工具调用、失败 8 次、两个求解会话（按六四开）、一次追问、都交付了
const REAL: Shape = { sessions: [{ turns: 68, calls: 48, fails: 5 }, { turns: 46, calls: 32, fails: 3 }], live: false, hints: 1, rounds: 1, repeat: 0.3 };
// demo-10：81 次模型调用、61 次工具调用、失败 9 次、第二个会话在途、一条指导
const DEMO10: Shape = { sessions: [{ turns: 48, calls: 36, fails: 5 }, { turns: 33, calls: 25, fails: 4 }], live: true, hints: 1, rounds: 1, repeat: 0.3 };

describe("骨架在真题量级上的大小", () => {
  it("造出来的结构对：调用数、失败数、会话数与要的一致", () => {
    const tr = scaled(1, REAL);
    expect(tr.sessions.map((s) => [s.turns, s.calls, s.failed])).toEqual([[68, 48, 5], [46, 32, 3]]);
  });
  it("出错多少次骨架都一样大：出错的步并在组里，不再把骨架切碎", () => {
    const at = (f: number) => measure({ ...REAL, sessions: [{ turns: 68, calls: 48, fails: Math.round(f * 0.6) }, { turns: 46, calls: 32, fails: f - Math.round(f * 0.6) }] });
    const base = at(0);
    for (const f of [8, 16, 32]) {
      const m = at(f);
      // 只有会话最后一步恰好出错时多一个单独的节点
      expect(Math.abs(mid(m.nodes) - mid(base.nodes)), `失败 ${f}`).toBeLessThanOrEqual(1);
      expect(m.nodes[m.nodes.length - 1] - base.nodes[base.nodes.length - 1], `失败 ${f}`).toBeLessThanOrEqual(2);
    }
  });

  it("规模表：真题的结构、三倍的量、每个会话分到四轮，骨架都在 40 个节点以内", () => {
    const rows: string[] = [];
    const row = (name: string, shape: Shape) => { const m = measure(shape); rows.push(`${name}: 节点 ${m.nodes[0]}–${mid(m.nodes)}–${m.nodes[m.nodes.length - 1]}, 倍数 ${m.zoom[0].toFixed(2)}–${mid(m.zoom).toFixed(2)}–${m.zoom[m.zoom.length - 1].toFixed(2)}`); return m; };
    const all = [
      row("demo-10 的结构（81/61/失败 9，第二个会话在途）", DEMO10),
      row("真题的结构（114/80/失败 8）", REAL),
      row("114/80/失败 32", { ...REAL, sessions: [{ turns: 68, calls: 48, fails: 19 }, { turns: 46, calls: 32, fails: 13 }] }),
      ...[2, 3, 4].map((rd) => row(`114/80/失败 8，每个会话 ${rd} 轮`, { ...REAL, rounds: rd })),
      ...[2, 3].map((k) => row(`${114 * k}/${80 * k}/失败 ${8 * k}`, { ...REAL, sessions: REAL.sessions.map((s) => ({ turns: s.turns * k, calls: s.calls * k, fails: s.fails * k })) })),
    ];
    if (process.env.XG_TABLE) console.log(rows.join("\n"));
    for (const m of all) expect(m.nodes[m.nodes.length - 1], rows.join("; ")).toBeLessThanOrEqual(SKELETON_OVER);
    // 真题的结构：1280×720 铺满不低于 0.8 倍
    expect(all[1].zoom[0], rows.join("; ")).toBeGreaterThanOrEqual(0.8);
  });
});
