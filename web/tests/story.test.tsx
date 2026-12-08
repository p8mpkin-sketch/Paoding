// 任务页“过程”：工作记录（model/story.ts 与 ui/TaskStory.tsx）。
// 模型：段落怎么分、动作怎么汇总、要点与“卡住、重复”的标记怎么数；性质——轨迹里的每一条恰好落在一个段落里。
// 界面：默认是一篇记录（叙述为主、动作一行）；三层展开；进度带；人的操作与紧跟的自述同段；搜索、键盘、与执行轨迹互跳。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { ActItem } from "../src/api/activity-types";
import type { Event } from "../src/api/types";
import { headline } from "../src/model/groups";
import { FAIL_STREAK, paraMatches, progressOf, READ_STREAK, storyOf, summarize, sumWord, troubleOf } from "../src/model/story";
import { buildTrace, entryAtom } from "../src/model/trace";
import { Cockpit } from "../src/pages/Cockpit";
import { TaskStory } from "../src/ui/TaskStory";
import { liveSession, renderWith, rig, rng } from "./helpers";

afterEach(cleanup);

const $ = (c: ParentNode, sel: string) => c.querySelector<HTMLElement>(sel);
const $$ = (c: ParentNode, sel: string) => [...c.querySelectorAll<HTMLElement>(sel)];
const within = (c: ParentNode, sel: string) => { const e = c.querySelector<HTMLElement>(sel); if (!e) throw new Error(`找不到 ${sel}`); return e; };
let seq = 0;
const ev = (kind: string, body: Record<string, unknown>, actor: Partial<Event["actor"]> = { kind: "sinan", id: "sinan" }, ts?: number): Event => {
  seq++;
  return { v: 1, seq, problem_id: "p", ts: ts ?? seq * 1000, actor: { kind: "sinan", id: "sinan", ...actor } as Event["actor"], kind, body, idem_key: `k${seq}`, prev_hash: "", hash: "" } as unknown as Event;
};
const HUMAN = { kind: "human", id: "me" } as const;

/** 一串活动的短写：T 模型调用、K 思考、S"…" 自述、工具调用写成 [工具, 命令, 成功与否]；自动配上结果。 */
type A = "T" | "K" | { say: string } | { call: [string, string, (boolean | null)?] } | { end: boolean } | { cut: true };
function feed(xs: A[], t0 = 0, step = 1000): ActItem[] {
  const out: Record<string, unknown>[] = [];
  let t = t0;
  xs.forEach((x, i) => {
    t += step;
    if (x === "T") out.push({ kind: "turn", model: "m", in: 10, out: 5, cache_read: 0, cache_write: 0, stop: "tool_use", t });
    else if (x === "K") out.push({ kind: "think", text: `想法 ${i}`, t });
    else if ("say" in x) out.push({ kind: "say", text: x.say, t });
    else if ("cut" in x) out.push({ kind: "turn", model: "m", in: 10, out: 5, cache_read: 0, cache_write: 0, stop: "max_tokens", t });
    else if ("end" in x) out.push({ kind: "end", ok: x.end, gist: "", t });
    else {
      const [tool, gist, ok] = x.call;
      out.push({ kind: "call", tool, gist, id: `c${i}`, t });
      if (ok !== null) out.push({ kind: "result", id: `c${i}`, ok: ok ?? true, gist: "out", t: t + 100 });
    }
  });
  return out.map((x, i) => ({ n: i + 1, round: 1, ...x })) as ActItem[];
}
const say = (s: string): A => ({ say: s });
const call = (tool: string, gist: string, ok: boolean | null = true): A => ({ call: [tool, gist, ok] });

/** 一个求解会话的轨迹：给活动，外加会话里发生的事件（时刻相对会话开始）。 */
function session(xs: A[], more: (lease: string, t0: number) => Event[] = () => [], live = false) {
  seq = 0;
  const open = ev("open_problem", { title: "t" }, HUMAN, 1000);
  const lease = ev("lease", { kind: "solve", holder: "sinan" }, undefined, 2000);
  const L = `l_${lease.seq}`;
  const extra = more(L, 2000);
  const trace = buildTrace([open, lease, ...extra].sort((a, b) => a.ts - b.ts), { [L]: { items: feed(xs), anchored: null, live, now: null } });
  return { trace, story: storyOf(trace), L };
}
const shape = (s: ReturnType<typeof storyOf>) => s.paras.map((p) => (p.type === "work" ? `${p.human ? "你+" : ""}说${p.says.length}做${p.calls.length}` : p.type === "chapter" ? `章:${p.entry!.ev?.kind}` : `事:${p.entry!.ev?.kind ?? p.entry!.kind}`));

describe("工作记录的模型（纯函数）", () => {
  it("一段 = 一句自述连同它后面没有自述的那些动作；下一句自述另起一段", () => {
    const { story } = session(["K", "T", say("先看结构。"), call("exec", "ls"), "T", call("Read", "a.py"), "T", call("Read", "b.py"), "T", say("读完了，改。"), "T", call("Edit", "a.py")]);
    expect(shape(story)).toEqual(["你+说0做0", "章:lease", "说1做3", "说1做1"]);
    const [, , a, b] = story.paras;
    expect(a.says[0].text).toBe("先看结构。");
    expect(a.heads.map((x) => x.kind)).toEqual(["think", "turn", "turn", "turn"]);
    expect(summarize(a.calls).map(sumWord)).toEqual(["已执行 1 条命令", "读了 2 个文件"]);
    expect(summarize(b.calls).map(sumWord)).toEqual(["改了 1 个文件"]);
    expect(a.marks).toEqual([]);
  });

  it("开头没有自述就动手的一段：没有叙述行，标“这段没有说明”，数的就是这一段的动作", () => {
    const { story } = session(["T", call("exec", "git status"), "T", call("exec", "ls"), "T", say("开始。")]);
    const p = story.paras.find((x) => x.type === "work" && !x.human && x.calls.length === 2)!;
    expect(p.says).toHaveLength(0);
    expect(p.marks).toEqual([{ kind: "silent", n: 2, keys: p.calls.map((c) => c.key) }]);
    // 有自述的段不标
    expect(story.paras.filter((x) => x.marks.some((m) => m.kind === "silent"))).toHaveLength(1);
  });

  it("人的操作单独起一段；紧跟着的那一步有自述就并进同一段；没有自述就各是各的", () => {
    const { story } = session(["T", say("跑全量测试。"), "T", call("exec", "pytest"), "K", "T", say("按你的指导，只跑一个文件。"), "T", call("exec", "pytest a")],
      (_L, t0) => [ev("hint", { text: "只跑一个文件" }, HUMAN, t0 + 4500)]);
    const you = story.paras.find((p) => p.human?.ev?.kind === "hint")!;
    expect(you.says.map((x) => x.text)).toEqual(["按你的指导，只跑一个文件。"]);
    expect(you.calls).toHaveLength(1);
    const { story: s2 } = session(["T", say("跑。"), "T", call("exec", "a"), "T", call("exec", "b")], (_L, t0) => [ev("hint", { text: "停一下" }, HUMAN, t0 + 2500)]);
    const y2 = s2.paras.find((p) => p.human?.ev?.kind === "hint")!;
    expect([y2.says.length, y2.calls.length]).toEqual([0, 0]);
    expect(s2.paras[s2.paras.indexOf(y2) + 1].marks.map((m) => m.kind)).toEqual(["silent"]);
  });

  it("会话起止、交付、判定是章节；其余事件各占一行；会话登记的文件跟着动作走", () => {
    const { story, L } = session(["T", say("做。"), "T", call("exec", "make")], (L, t0) => [
      ev("register_artifact", { class: "authored", producer: { session: L } }, { kind: "adapter", id: "a", session: L }, t0 + 3500),
      ev("budget_mark", { mark: "soft" }, undefined, t0 + 4000),
      ev("deliver", { outcome: "answered", claims: [] }, { kind: "adapter", id: "a", session: L }, t0 + 5000),
      ev("release", { lease: L, outcome: "done" }, undefined, t0 + 6000),
    ]);
    expect(shape(story)).toEqual(["你+说0做0", "章:lease", "说1做1", "事:budget_mark", "章:deliver", "章:release"]);
    expect(story.paras[2].extras).toHaveLength(1);
    // 要点挂在会话结束处：做了什么（数的）、它说了什么（最后一条自述的首句）、交付（事件）
    const end = story.paras.at(-1)!;
    expect(end.points.map((p) => p.kind)).toEqual(["did", "found", "delivered"]);
    const found = end.points.find((p) => p.kind === "found")!;
    expect(found.kind === "found" && found.text).toBe("做。");
    expect(found.kind === "found" && story.byEntry.get(found.key)).toBe(story.paras[2].key);
    expect(story.paras.filter((p) => p.points.length > 0)).toHaveLength(1);
    expect(L).toBeTruthy();
  });

  it("没有自述的会话，要点里没有“它说”这一条；没有动作就没有“做了”", () => {
    const { story } = session(["T", call("exec", "a")], (L, t0) => [ev("release", { lease: L, outcome: "done" }, undefined, t0 + 9000)]);
    expect(story.paras.at(-1)!.points.map((p) => p.kind)).toEqual(["did"]);
    const { story: s2 } = session(["T", say("没什么可做的。")], (L, t0) => [ev("release", { lease: L, outcome: "done" }, undefined, t0 + 9000)]);
    expect(s2.paras.at(-1)!.points.map((p) => p.kind)).toEqual(["found"]);
  });

  it(`同一签名连续失败到 ${FAIL_STREAK} 次才标，数的是哪几条写在标记里；中间成功一次就重新数`, () => {
    const fail = (g: string) => call("exec", g, false);
    const { story } = session(["T", say("试。"), "T", fail("pytest a"), "T", call("exec", "cat x"), "T", fail("pytest b"), "T", say("再试。"), "T", fail("pytest c"), "T", fail("pytest d")]);
    const [p1, p2] = story.paras.filter((p) => p.type === "work" && p.says.length);
    expect(p1.marks).toEqual([]);
    expect(p2.marks).toHaveLength(1);
    expect(p2.marks[0]).toMatchObject({ kind: "fail-streak", n: 4, name: "pytest" });
    expect(p2.marks[0].keys).toHaveLength(4);
    expect(new Set(p2.marks[0].keys.map((k) => story.byEntry.get(k)))).toEqual(new Set([p1.key, p2.key]));
    const { story: s2 } = session(["T", say("试。"), "T", fail("pytest a"), "T", fail("pytest b"), "T", call("exec", "pytest c"), "T", fail("pytest d"), "T", fail("pytest e")]);
    expect(s2.paras.flatMap((p) => p.marks)).toEqual([]);
  });

  it(`连着读了超过 ${READ_STREAK} 个文件而没有改任何文件才标；改过一次就重新数；exec 里的 cat 不算读文件`, () => {
    const reads = (n: number, from = 0): A[] => Array.from({ length: n }, (_, i) => ["T", call("Read", `f${from + i}.py`)] as A[]).flat();
    const { story } = session(["T", say("读。"), ...reads(READ_STREAK + 2)]);
    expect(story.paras.flatMap((p) => p.marks)).toMatchObject([{ kind: "read-streak", n: READ_STREAK + 2 }]);
    expect(session(["T", say("读。"), ...reads(READ_STREAK)]).story.paras.flatMap((p) => p.marks)).toEqual([]);
    expect(session(["T", say("读。"), ...reads(6), "T", call("Edit", "a.py"), ...reads(6, 6)]).story.paras.flatMap((p) => p.marks)).toEqual([]);
    const cats: A[] = Array.from({ length: 14 }, (_, i) => ["T", say(`看 ${i}`), "T", call("exec", `cat f${i}`)] as A[]).flat();
    expect(session(cats).story.paras.flatMap((p) => p.marks)).toEqual([]);
  });

  it("异常落在它所属的那一段上：出错、没等到结果、到输出上限；在途的那一条单列", () => {
    const { story } = session(["T", say("做。"), "T", call("exec", "a", false), "T", call("WebFetch", "u", false), { cut: true }, say("说到一半"), "T", call("exec", "b", null)], undefined, true);
    const [p1, p2] = story.paras.filter((p) => p.type === "work" && p.says.length);
    expect(troubleOf(p1).failed).toHaveLength(2);
    expect(troubleOf(p2).cut).toHaveLength(1);
    expect(troubleOf(p2).now).toHaveLength(1);
    const dead = session(["T", say("做。"), "T", call("exec", "b", null)]).story.paras.find((p) => p.calls.length)!;
    expect(troubleOf(dead).gone).toHaveLength(1);
  });

  it("搜索：自述、命令里有这个词的段落算命中；进度带取在途会话最后一条自述的首句", () => {
    const { story, trace } = session(["T", say("先看结构。然后再说。"), "T", call("exec", "ls -la src"), "T", say("改 parse_date。别的不动。"), "T", call("Edit", "dates.py", null)], undefined, true);
    const hit = (q: string) => story.paras.filter((p) => p.type === "work" && paraMatches(p, q)).length;
    expect([hit("结构"), hit("ls -la"), hit("PARSE_DATE"), hit("没有的词")]).toEqual([1, 1, 1, 0]);
    const g = progressOf(trace, story);
    expect(g).toMatchObject({ active: true, round: 1, doing: "改 parse_date。", now: "Edit dates.py" });
    expect(g.doingPara).toBe(story.paras.at(-1)!.key);
  });

  it("进度带的会话：正在动的那个（在途的求解优先），其余在途的只给个数；入账说明数的是这个会话已入账的活动条目", () => {
    seq = 0;
    const open = ev("open_problem", { title: "t" }, HUMAN, 1000);
    const solve = ev("lease", { kind: "solve", holder: "sinan" }, undefined, 2000);
    const verify = ev("lease", { kind: "verify", holder: "sinan" }, undefined, 3000);
    const S = `l_${solve.seq}`, V = `l_${verify.seq}`;
    const items = feed(["T", say("先看。再说。"), "T", call("exec", "ls"), "T", call("exec", "pytest", null)]);
    const trace = buildTrace([open, solve, verify], {
      [S]: { items, anchored: 3, live: true, now: null },
      [V]: { items: feed(["T", say("复核中。")], 2000), anchored: null, live: true, now: null },
    });
    const story = storyOf(trace);
    const g = progressOf(trace, story);
    // 复核会话开始得更晚，但进度带仍是在途的求解
    expect(g).toMatchObject({ lease: S, kind: "solve", active: true, doing: "先看。" });
    expect(g.others).toHaveLength(1);
    expect(g.others[0]).toMatchObject({ lease: V, kind: "verify" });
    expect(story.byEntry.has(g.others[0].key!)).toBe(true);
    // 活动条目 1–3 已入账（模型调用、自述、模型调用），其余还没有；调用与它的结果算一条
    const own = trace.entries.filter((x) => x.lease === S && x.item);
    expect(g.ledger).toEqual({ done: own.filter((x) => x.anchored === true).length, total: own.length });
    expect(g.ledger!.done).toBe(3);
    expect(g.ledger!.done).toBeLessThan(g.ledger!.total);
    // 这个会话的活动不登记进事件账：没有入账说明
    const plain = session(["T", say("做。")], undefined, true);
    expect(progressOf(plain.trace, plain.story)).toMatchObject({ ledger: null, others: [] });
    // 求解结束后只剩复核在途：进度带换成复核，不再有“其余”
    const done = buildTrace([open, solve, verify, ev("release", { lease: S, outcome: "done" }, undefined, 9000)], {
      [S]: { items, anchored: 99, live: false, now: null }, [V]: { items: feed(["T", say("复核中。")], 2000), anchored: null, live: true, now: null },
    });
    expect(progressOf(done, storyOf(done))).toMatchObject({ lease: V, kind: "verify", others: [] });
  });

  it("子任务（体质修炼 011）与主循环同时在跑：进度带说主循环，子任务进“同时在跑的”并带着它的目标；只剩子任务时说子任务", () => {
    seq = 0;
    const open = ev("open_problem", { title: "t" }, HUMAN, 1000);
    const main = ev("lease", { kind: "solve", holder: "sinan" }, undefined, 2000);
    const sub = ev("lease", { kind: "solve", target: "sp_9", holder: "sinan" }, undefined, 3000);
    const M = `l_${main.seq}`, S = `l_${sub.seq}`;
    const trace = buildTrace([open, main, sub], {
      [M]: { items: feed(["T", say("分出去了。")]), anchored: null, live: true, now: null },
      [S]: { items: feed(["T", say("在跑 /b。")], 2000), anchored: null, live: true, now: null },
    });
    const g = progressOf(trace, storyOf(trace));
    expect(g).toMatchObject({ lease: M, kind: "solve", target: null, doing: "分出去了。" });
    expect(g.others).toEqual([expect.objectContaining({ lease: S, kind: "solve", target: "sp_9" })]);
    const left = buildTrace([open, main, sub, ev("release", { lease: M, outcome: "done" }, undefined, 9000)], {
      [M]: { items: feed(["T", say("分出去了。")]), anchored: null, live: false, now: null },
      [S]: { items: feed(["T", say("在跑 /b。")], 2000), anchored: null, live: true, now: null },
    });
    expect(progressOf(left, storyOf(left))).toMatchObject({ lease: S, target: "sp_9", others: [] });
  });

  it("性质：任意次序的活动与事件，轨迹里的每一条恰好落在一个段落里（不丢、不重），段内次序不变；标记与要点都能回指到条目", () => {
    const r = rng(20261130);
    const pick = <T,>(xs: T[]) => xs[Math.floor(r() * xs.length)];
    for (let round = 0; round < 300; round++) {
      seq = 0;
      const events: Event[] = [ev("open_problem", { title: "t" }, HUMAN, 500)];
      const acts: Record<string, { items: ActItem[]; anchored: null; live: boolean; now: null }> = {};
      const sessions = 1 + Math.floor(r() * 3);
      let t0 = 1000;
      for (let s = 0; s < sessions; s++) {
        const lease = ev("lease", { kind: "solve", holder: "sinan" }, undefined, t0);
        const L = `l_${lease.seq}`;
        events.push(lease);
        const n = Math.floor(r() * 40);
        const xs: A[] = Array.from({ length: n }, (): A => pick<A>(["T", "T", "K", say("说一句。再说一句"), call("exec", pick(["pytest a", "cat b", "ls"]), pick([true, true, false, null])), call("Read", `f${Math.floor(r() * 30)}`), call(pick(["Edit", "WebFetch"]), "x", pick([true, false])), { cut: true }, { end: r() < 0.8 }]));
        if (r() < 0.2 || n === 0) { /* 没有活动的会话（严格道）：只有事件账里的执行 */ }
        else acts[L] = { items: feed(xs, 0, 1000), anchored: null, live: s === sessions - 1 && r() < 0.5, now: null };
        const span = (n + 2) * 1000;
        const k = Math.floor(r() * 5);
        for (let i = 0; i < k; i++) {
          const at = t0 + Math.floor(r() * span);
          const kind = pick(["hint", "follow_up", "budget_mark", "deliver", "request_scope", "register_artifact", "alert", "approve", "exec"]);
          if (kind === "exec") events.push(ev("register_artifact", { class: "exec", producer: { session: L }, exec: { tool: "shell", command: pick(["curl a", "curl b"]), exit_code: pick([0, 0, 1]) } }, { kind: "executor", id: "x" }, at));
          else if (kind === "register_artifact") events.push(ev(kind, { class: "authored", producer: { session: L } }, { kind: "adapter", id: "a", session: L }, at));
          else if (kind === "deliver") events.push(ev(kind, { outcome: "answered", claims: [] }, { kind: "adapter", id: "a", session: L }, at));
          else if (kind === "hint" || kind === "follow_up" || kind === "approve") events.push(ev(kind, { text: "人说的话" }, HUMAN, at));
          else events.push(ev(kind, { text: "x" }, undefined, at));
        }
        if (s < sessions - 1 || r() < 0.5) events.push(ev("release", { lease: L, outcome: "done" }, undefined, t0 + span + 10));
        t0 += span + 1000;
      }
      events.sort((a, b) => a.ts - b.ts || a.seq - b.seq);
      const trace = buildTrace(events, acts);
      const story = storyOf(trace);
      const all = story.paras.flatMap((p) => p.items.map((x) => x.key));
      // 不丢、不重
      expect([...all].sort()).toEqual(trace.entries.map((x) => x.key).sort());
      expect(new Set(all).size).toBe(all.length);
      const byKey = new Map(trace.entries.map((x) => [x.key, x]));
      for (const p of story.paras) {
        // 段内次序不变；段落的各部分正好拼成这一段
        const order = p.items.map((x) => x.order);
        expect(order).toEqual([...order].sort((a, b) => a - b));
        const parts = [...(p.human ? [p.human] : []), ...p.says, ...p.heads, ...p.calls, ...p.extras, ...(p.entry ? [p.entry] : [])];
        expect(parts.map((x) => x.key).sort()).toEqual(p.items.map((x) => x.key).sort());
        expect(p.says.every((x) => x.kind === "say") && p.calls.every((x) => x.kind === "call")).toBe(true);
        expect(story.paras.filter((o) => o.key === p.key)).toHaveLength(1);
        for (const x of p.items) expect(story.byEntry.get(x.key)).toBe(p.key);
        // 标记是数出来的：数的每一条都在，条数对得上；连续失败的都是同一签名的出错调用
        for (const m of p.marks) {
          expect(m.n).toBe(m.keys.length);
          expect(m.keys.every((k) => byKey.has(k))).toBe(true);
          if (m.kind === "fail-streak") {
            expect(m.n).toBeGreaterThanOrEqual(FAIL_STREAK);
            expect(m.keys.every((k) => byKey.get(k)!.state === "bad")).toBe(true);
            expect(new Set(m.keys.map((k) => entryAtom(byKey.get(k)!).sig)).size).toBe(1);
          }
          if (m.kind === "read-streak") { expect(m.n).toBeGreaterThan(READ_STREAK); expect(m.keys.every((k) => byKey.get(k)!.tool === "Read")).toBe(true); }
          if (m.kind === "silent") expect(p.says.length === 0 && !p.human && p.calls.length > 0).toBe(true);
        }
        // 要点不编：它说的那句是某条自述的首句；交付是事件；做了什么数的是已有的调用
        for (const pt of p.points) {
          if (pt.kind === "found") expect(headline(byKey.get(pt.key)!.text, true)).toBe(pt.text);
          if (pt.kind === "did") expect(pt.keys.every((k) => byKey.get(k)?.kind === "call")).toBe(true);
          if (pt.kind === "delivered") expect(byKey.get(pt.entry.key)!.ev).toBeDefined();
        }
      }
    }
  });
});

describe("过程：工作记录（假后端 demo-10：两个会话、八十多次模型调用、六十多次工具调用）", () => {
  const open10 = async (pid = "demo-10") => {
    const r = rig();
    const v = renderWith(r, <Cockpit pid={pid} asOf={null} node={null} />);
    await waitFor(() => expect($(v.container, '[data-task-tab="steps"]')).not.toBeNull());
    fireEvent.click($(v.container, '[data-task-tab="steps"]')!);
    const story = await waitFor(() => { const t = $(v.container, "[data-story]"); expect(t?.querySelectorAll("[data-say]").length).toBeGreaterThan(pid === "demo-10" ? 15 : 1); return t!; });
    return { ...v, story };
  };
  const para = (story: HTMLElement, text: string) => $$(story, '[data-para-type="work"]').find((p) => p.textContent!.includes(text))!;

  it("默认是一篇记录：每段是自述原文加一行动作汇总；没有命令、输出、思考、逐条的模型调用；段落数远少于条目数", async () => {
    const { story } = await open10();
    const works = $$(story, '[data-para-type="work"]');
    expect(works.length).toBeGreaterThanOrEqual(18);
    expect(works.length).toBeLessThanOrEqual(30);
    expect(story.querySelector("[data-acts]")).toBeNull();
    expect(story.querySelector("[data-raw]")).toBeNull();
    expect(story.querySelector("[data-heads]")).toBeNull();
    expect(story.textContent).not.toContain("rg -n");
    const p = para(story, "先看仓库结构，再把 parse_date 的调用方找全");
    expect($(p, "[data-sum]")!.textContent).toBe("已执行 2 条命令 · 读了 12 个文件");
    expect($(p, '[data-mark="read-streak"]')!.textContent).toBe("已连续读了 12 个文件");
    // 自述是原文，一字不改
    expect($(p, "[data-say]")!.textContent).toContain("先看仓库结构，再把 parse_date 的调用方找全，逐个读一遍。");
  });

  it("三层展开：点动作行出动作清单（连续同类并成一行），点一条出原始面板（命令在上、输出在下、同一个面板）", async () => {
    const { story } = await open10();
    const p = para(story, "先看仓库结构，再把 parse_date 的调用方找全");
    fireEvent.click($(p, '[data-action="para-toggle"]')!);
    const acts = await waitFor(() => { const a = $(p, "[data-acts]"); expect(a).not.toBeNull(); return a!; });
    expect($$(acts, ":scope > [data-act]")).toHaveLength(2);
    const run = $(acts, ":scope > [data-run]")!;
    expect(run.getAttribute("data-run-count")).toBe("12");
    expect(p.querySelector("[data-raw]")).toBeNull();
    fireEvent.click($(acts, '[data-act] [data-action="act-toggle"]')!);
    const raw = await waitFor(() => { const x = $(p, "[data-raw]"); expect(x).not.toBeNull(); return x!; });
    expect($(raw, "[data-raw-command]")!.textContent).toBe("ls -la src tests");
    expect($(raw, "[data-raw-output]")!.textContent).toContain("test_dates.py");
    expect(raw.querySelectorAll(".st-code")).toHaveLength(1);
    fireEvent.click($(run, '[data-action="run-toggle"]')!);
    await waitFor(() => expect(run.querySelectorAll("[data-act]")).toHaveLength(12));
  });

  it("异常与数出来的标记在动作行上：其中几条失败、输出被截断、同一类命令连续失败；点标记看到数的是哪几条", async () => {
    const { story } = await open10();
    const p = para(story, "十二个调用方读完了");
    expect($(p, '[data-flag="failed"]')!.textContent).toBe("其中 1 条失败");
    expect($(p, '[data-flag="truncated"]')!.textContent).toBe("1 条输出被截断");
    const q = para(story, "复现成功：带偏移量的输入被截掉了偏移");
    const mark = $(q, '[data-mark="fail-streak"]')!;
    expect(mark.textContent).toBe("python 命令已连续失败 3 次");
    fireEvent.click(mark);
    await waitFor(() => expect(q.querySelectorAll("[data-mark-entry]")).toHaveLength(3));
    expect($(para(story, "整理交付说明"), '[data-flag="cut"]')!.textContent).toBe("模型输出到上限");
    const silent = $(story, '[data-mark="silent"]')!;
    expect(silent.closest("[data-para]")!.querySelector("[data-say]")).toBeNull();
    // “没有说明”紧跟在动作摘要后面（同一行），不另占一行
    expect(silent.textContent).toBe("没有说明");
    expect(silent.previousElementSibling!.getAttribute("data-action")).toBe("para-toggle");
    // 思考与模型调用的入口、时刻收在行尾的一组里；标记紧贴动作摘要
    for (const line of $$(story, "[data-action-line]")) {
      const kids = [...line.children];
      expect(kids.findIndex((k) => k.classList.contains("st-line-r"))).toBe(kids.length - 1);
      expect(line.querySelectorAll(':scope > [data-action="heads-toggle"], :scope > time')).toHaveLength(0);
    }
  });

  it("人的操作醒目，并与紧接着的自述同段；会话结束处有要点，每条回指到自述或事件", async () => {
    const { story } = await open10();
    const you = $(story, '[data-para][data-human="hint"]')!;
    expect($(you, "[data-you]")!.textContent).toContain("夏令时那两条先别管");
    expect($(you, "[data-say]")!.textContent).toContain("按你的指导");
    expect($(story, '[data-para][data-human="follow_up"]')).not.toBeNull();
    const pts = $(story, '[data-chapter-kind="release"] [data-points]')!;
    expect($$(pts, "[data-point]").map((x) => x.getAttribute("data-point"))).toEqual(["did", "found", "delivered"]);
    expect($(pts, '[data-point="found"]')!.textContent).toContain("交付前把全量测试再跑一遍。");
    fireEvent.click($(pts, "[data-point-para]")!);
    await waitFor(() => expect(para(story, "交付前把全量测试再跑一遍").getAttribute("data-selected")).toBe("true"));
    // 在途的会话还没有要点
    expect($$(story, "[data-points]")).toHaveLength(1);
  });

  it("进度带：会话状态、第几轮、最后一条自述的首句、用时、花费、次数；思考收在动作行尾部，点开才看", async () => {
    const { story } = await open10();
    const band = $(story, "[data-story-band]")!;
    expect($(band, "[data-band-state]")!.textContent).toBe("求解会话在做");
    expect($(band, "[data-band-round]")!.textContent).toBe("第 1 轮");
    expect($(band, "[data-band-doing]")!.textContent).toBe("最后把全量测试跑一遍，确认没有带坏别的。");
    expect($(band, "[data-band-counts]")!.textContent).toMatch(/^模型 8\d · 工具 6\d$/);
    const p = para(story, "复现成功：带偏移量的输入被截掉了偏移");
    expect(p.textContent).not.toContain("strptime 的格式串");
    fireEvent.click($(p, '[data-action="heads-toggle"]')!);
    await waitFor(() => expect($(p, "[data-think]")!.textContent).toContain("strptime 的格式串只取了前 19 个字符"));
  });

  it("全部展开只到动作清单一层，不出原始输出；全部收起回到一篇记录", async () => {
    const { story } = await open10();
    fireEvent.click($(story, '[data-action="story-expand"]')!);
    await waitFor(() => expect(story.querySelectorAll("[data-acts]").length).toBeGreaterThan(15));
    expect(story.querySelector("[data-raw]")).toBeNull();
    expect(story.querySelector("[data-heads]")).toBeNull();
    fireEvent.click($(story, '[data-action="story-collapse"]')!);
    await waitFor(() => expect(story.querySelector("[data-acts]")).toBeNull());
  });

  it("搜索：命中的段落照常、其余变淡；命中的是命令时那一段的动作清单打开且不合并", async () => {
    const { story } = await open10();
    fireEvent.change($(story, "[data-story-search]")!, { target: { value: "src/calendar/ics.py" } });
    await waitFor(() => expect($(story, "[data-story-hits]")!.textContent).toBe("1 段命中"));
    const hit = $(story, "[data-para].hit")!;
    expect(hit.querySelector("[data-run]")).toBeNull();
    // 命令里有这个路径的一条、输出里有这个路径的一条（rg 的结果）
    expect($$(hit, "[data-act].hit")).toHaveLength(2);
    expect($$(story, "[data-para].dim").length).toBeGreaterThan(15);
    fireEvent.change($(story, "[data-story-search]")!, { target: { value: "" } });
    await waitFor(() => expect(story.querySelector("[data-para].dim")).toBeNull());
    expect(story.querySelector("[data-acts]")).toBeNull();
  });

  it("键盘：j / k 在段落间走，Enter 展开或收起动作清单，Esc 逐层收起（原始输出、动作清单、搜索）", async () => {
    const { story } = await open10();
    const key = (k: string) => fireEvent.keyDown(window, { key: k });
    const sel = () => $(story, '[data-para][data-selected="true"]');
    key("k");
    await waitFor(() => expect(sel()!.textContent).toContain("最后把全量测试跑一遍"));
    key("k");
    await waitFor(() => expect(sel()!.textContent).toContain("digest 与 cleanup"));
    key("Enter");
    await waitFor(() => expect(sel()!.querySelector("[data-acts]")).not.toBeNull());
    fireEvent.click($(sel()!, '[data-action="act-toggle"]')!);
    await waitFor(() => expect(sel()!.querySelector("[data-raw]")).not.toBeNull());
    key("Escape");
    await waitFor(() => expect(sel()!.querySelector("[data-raw]")).toBeNull());
    expect(sel()!.querySelector("[data-acts]")).not.toBeNull();
    key("Escape");
    await waitFor(() => expect(sel()!.querySelector("[data-acts]")).toBeNull());
    key("j");
    await waitFor(() => expect(sel()!.textContent).toContain("最后把全量测试跑一遍"));
  });

  it("与执行轨迹互跳：原始面板里“在执行轨迹里看”落到结构下的那一条；那一条上“在过程里看这一段”回到这一段并展开", async () => {
    const { story, container } = await open10();
    const p = para(story, "全量测试里有 4 条失败");
    fireEvent.click($(p, '[data-action="para-toggle"]')!);
    fireEvent.click(await waitFor(() => { const b = $$(p, '[data-action="act-toggle"]').at(-1); expect(b).toBeDefined(); return b!; }));
    fireEvent.click(await waitFor(() => { const b = $(p, '[data-action="story-to-exec"]'); expect(b).not.toBeNull(); return b!; }));
    const row = await waitFor(() => { const x = $(container, '[data-trace] [data-step][data-selected="true"]'); expect(x).not.toBeNull(); return x!; });
    expect(row.textContent).toContain("python repro/tz_repro.py");
    expect($(container, '[data-action="struct-trace"]')!.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click($(row, '[data-action="row-toggle"]')!);
    fireEvent.click(await waitFor(() => { const b = $(row, '[data-action="trace-to-story"]'); expect(b).not.toBeNull(); return b!; }));
    const back = await waitFor(() => { const x = $(container, '[data-story] [data-para][data-selected="true"]'); expect(x).not.toBeNull(); return x!; });
    expect(back.textContent).toContain("全量测试里有 4 条失败");
    expect(back.querySelector(`[data-raw]`)).not.toBeNull();
    // 进度带上的入口只是打开执行轨迹
    fireEvent.click($(container, '[data-action="story-open-exec"]')!);
    await waitFor(() => expect($(container, "[data-trace]")).not.toBeNull());
  });

  it("已交付的任务（demo-6）：交付是章节，要点里有交付的那句；回放拨到会话中途时记录只到那一刻", async () => {
    const { story } = await open10("demo-6");
    expect($(story, '[data-chapter-kind="deliver"]')!.textContent).toContain("交出结果（完整回答），附 6 条主张");
    expect($(story, '[data-point="delivered"]')!.textContent).toContain("交出结果（完整回答），附 6 条主张");
    expect($(story, "[data-band-state]")!.textContent).not.toContain("在做");
    cleanup();
    const r = rig();
    const dlv = (await r.api.events("demo-6", 0)).events.find((e) => e.kind === "deliver")!;
    const v = renderWith(r, <Cockpit pid="demo-6" asOf={dlv.seq - 1} node={null} />);
    await waitFor(() => expect($(v.container, '[data-task-tab="steps"]')).not.toBeNull());
    fireEvent.click($(v.container, '[data-task-tab="steps"]')!);
    await waitFor(() => expect($(v.container, "[data-story] [data-chapter]")).not.toBeNull());
    expect($(v.container, '[data-story] [data-chapter-kind="deliver"]')).toBeNull();
    expect($(v.container, "[data-story] [data-points]")).toBeNull();
  });

  it("假后端 demo-11（求解与复核同时在途，复核开始得更晚）：进度带是求解，复核折成“+1 个会话”，点开列出、点了落到复核的章节", async () => {
    const { story } = await open10("demo-11");
    const band = within(story, "[data-story-band]");
    await waitFor(() => expect(within(band, "[data-band-state]").textContent).toBe("求解会话在做"));
    expect(within(band, "[data-band-doing]").textContent).toBe("只导出了第一批：循环里忘了把游标往后推。");
    const more = await waitFor(() => { const b = band.querySelector<HTMLElement>('[data-action="band-others"]'); expect(b).not.toBeNull(); return b!; });
    expect(more.textContent).toBe("+1 个会话");
    expect(band.querySelector("[data-band-others]")).toBeNull();
    // 记录里两个在途会话的章节都在；复核那个开始得晚
    const live = [...story.querySelectorAll<HTMLElement>('[data-chapter-kind="lease"].on')];
    expect(live.map((x) => x.textContent!.slice(0, 4))).toEqual(["求解会话", "复核会话"]);
    fireEvent.click(more);
    const row = await waitFor(() => { const x = band.querySelector<HTMLElement>("[data-band-other]"); expect(x).not.toBeNull(); return x!; });
    expect(row.textContent).toContain("复核会话");
    expect(band.querySelectorAll("[data-band-other]")).toHaveLength(1);
    fireEvent.click(row);
    await waitFor(() => expect(story.querySelector<HTMLElement>('[data-chapter][data-selected="true"]')!.textContent).toContain("复核会话"));
    // 复核自己的那一段也在记录里
    expect(story.textContent).toContain("先把交付引用的那条测试重跑一遍");
  });

  it("两个会话同时在跑：进度带是在途的求解，其余折成“+1 个会话”，点开才列，点一条落到它的章节", async () => {
    const r = rig();
    const vm = (await liveSession(r, "demo-7")).getState().vm!;
    seq = 0;
    const open = ev("open_problem", { title: "t" }, HUMAN, 1000);
    const solve = ev("lease", { kind: "solve", holder: "sinan" }, undefined, 2000);
    const verify = ev("lease", { kind: "verify", holder: "sinan" }, undefined, 3000);
    const S = `l_${solve.seq}`, V = `l_${verify.seq}`;
    const trace = buildTrace([open, solve, verify], {
      [S]: { items: feed(["T", say("先看结构。"), "T", call("exec", "ls")]), anchored: 2, live: true, now: null },
      [V]: { items: feed(["T", say("复核中。")], 2000), anchored: null, live: true, now: null },
    });
    const picked: string[] = [];
    const { container } = renderWith(r, <TaskStory data={{ trace, error: null, actErrors: {}, t0: 1000 }} vm={vm} seq={vm.seq} live actions={<button type="button" data-action="band-x" onClick={() => picked.push("x")}>操作</button>} />);
    const band = $(container, "[data-story-band]")!;
    expect($(band, "[data-band-state]")!.textContent).toBe("求解会话在做");
    expect($(band, "[data-band-doing]")!.textContent).toBe("先看结构。");
    expect($(band, "[data-band-ledger]")!.textContent).toMatch(/^已入账 2 \/ \d+ 条$/);
    expect($(band, "[data-band-actions] [data-action=band-x]")).not.toBeNull();
    const more = $(band, '[data-action="band-others"]')!;
    expect(more.textContent).toBe("+1 个会话");
    expect($(band, "[data-band-others]")).toBeNull();
    fireEvent.click(more);
    const row = await waitFor(() => { const x = $(band, `[data-band-other="${V}"]`); expect(x).not.toBeNull(); return x!; });
    expect(row.textContent).toContain(V);
    fireEvent.click(row);
    await waitFor(() => expect($(container, '[data-chapter][data-selected="true"]')!.textContent).toContain(V));
    expect($(band, "[data-band-others]")).toBeNull();
  });

  it("严格判定的任务（只有事件账）：过程照样排得出来，执行是没有说明的动作，不编叙述", async () => {
    const { container } = renderWith(rig(), <Cockpit pid="demo-1" asOf={null} node={null} />);
    await waitFor(() => expect($(container, '[data-task-tab="steps"]')).not.toBeNull());
    fireEvent.click($(container, '[data-task-tab="steps"]')!);
    const story = await waitFor(() => { const t = $(container, "[data-story]"); expect(t?.querySelectorAll("[data-para]").length).toBeGreaterThan(3); return t!; });
    expect(story.querySelector("[data-say]")).toBeNull();
    expect($(story, "[data-band-doing]")).not.toBeNull();
  });
});
