// 进度笔记与上下文接续（焚决 24）在界面上：怎么认、怎么说、在工作记录与执行图里落在哪、点开看到什么。
// 模型（model/memo.ts）是纯函数；界面只排版记录里已有的栏，记录的栏名与内部的名字不上屏；
// 正文取不到或读不懂时退回原来的样子，不空着、不报错。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { ActItem } from "../src/api/activity-types";
import type { ArtifactView, Event } from "../src/api/types";
import { defaultOpen, layoutExec, openAt } from "../src/model/execgraph";
import { CARRY_MEDIA, carryBrief, carryRows, isMemo, memoLine, memoOf, memoWord, NOTE_MEDIA, noteBrief, noteRows, parseCarry, parseNote, whyWord } from "../src/model/memo";
import { storyOf } from "../src/model/story";
import { buildTrace, filtersOf } from "../src/model/trace";
import { MemoCard } from "../src/ui/Memo";
import { TaskSteps } from "../src/ui/TaskLog";
import { TaskStory } from "../src/ui/TaskStory";
import { nodeText } from "../src/ui/execnode";
import { labelOf } from "../src/ui/TaskTrace";
import { liveSession, renderWith, rig, type Rig } from "./helpers";

afterEach(cleanup);

const $ = (c: ParentNode, sel: string) => c.querySelector<HTMLElement>(sel);
const $$ = (c: ParentNode, sel: string) => [...c.querySelectorAll<HTMLElement>(sel)];
const enc = (o: unknown) => new TextEncoder().encode(JSON.stringify(o));

/** 登记进账的一笔笔记（adapter 的 carry.note_bytes 写出来的样子）。 */
const NOTE = {
  v: 2, lease: "l_2", item: "解析输入", state: "done",
  confirmed: [{ fact: "输入是小端的 32 位长度前缀", refs: ["a_5", "a_7"] }],
  unverified: [{ fact: "校验和是 CRC32", refs: [], why: "没带留档编号" }],
  ruled_out: ["按行切：有的记录里有换行"],
  constraints: ["不要改 data/ 下的原件"],
  next: [],
  open: ["最后一段为什么多 4 个字节"],
};
/** 登记进账的一份接续包（carry.package）。 */
const CARRY = {
  carry: 2, lease: "l_2", mode: "notes", kind: "hard",
  trigger: { tokens: 97213, line: 96000 },
  carried: {
    v: 2, kind: "hard", current: "写解码器",
    items: [{ item: "解析输入", state: "done", notes: 2 }, { item: "写解码器", state: "doing", notes: 1 }],
    notes: 3, calls: 41, shown: { facts: 2, activity: 12, pairs: 3 },
    omitted: { activity: 29, workspace: 14, 新栏: 2, jobs: 0 }, chars: 8123,
  },
  system: "（系统提示词）",
  user: "# ⑧ 接续（第 2 次）\n上一个窗口的上下文长了……",
};

let seq = 0;
const ev = (kind: string, body: Record<string, unknown>, o: { actor?: Partial<Event["actor"]>; ts?: number; idem?: string } = {}): Event => {
  seq++;
  return { v: 1, seq, problem_id: "p", ts: o.ts ?? seq * 1000, actor: { kind: "sinan", id: "sinan", ...o.actor } as Event["actor"], kind, body, idem_key: o.idem ?? `k${seq}`, prev_hash: "", hash: "" } as unknown as Event;
};
const authored = (media: string, hash: string, lease: string, ts: number, idem: string) =>
  ev("register_artifact", { hash, size: 100, media_type: media, class: "authored" }, { actor: { kind: "adapter", id: "adapter", session: lease }, ts, idem });

describe("认：登记事件里哪条是进度笔记、哪条是接续", () => {
  it("看 media_type 与类别；接续是第几次取登记时的幂等键", () => {
    seq = 0;
    const note = authored(NOTE_MEDIA, "h1", "l_2", 1000, "note:l_2:ab12:7#0");
    expect(memoOf(note)).toEqual({ kind: "note", id: "a_1", hash: "h1" });
    const second = authored(CARRY_MEDIA, "h2", "l_2", 2000, "carry:l_2:2#0");
    expect(memoOf(second)).toEqual({ kind: "carry", id: "a_2", hash: "h2", n: 2, lease: "l_2" });
    const start = authored(CARRY_MEDIA, "h3", "l_9", 3000, "carry:l_9:0#0");
    expect(memoOf(start)).toMatchObject({ kind: "carry", n: 0, lease: "l_9" });
    const odd = authored(CARRY_MEDIA, "h4", "l_9", 4000, "别的键");
    expect(memoOf(odd)).toMatchObject({ kind: "carry", n: null, lease: null });
    // 别的会话写的文件、人上传的同名类型、别的事件都不算
    expect(memoOf(authored("text/markdown", "h5", "l_2", 5000, "k"))).toBeNull();
    expect(memoOf(ev("register_artifact", { hash: "h6", size: 1, media_type: NOTE_MEDIA, class: "input" }))).toBeNull();
    expect(memoOf(ev("add_fact", { title: "x" }))).toBeNull();
    expect(isMemo({ class: "authored", media_type: NOTE_MEDIA })).toBe(true);
    expect(isMemo({ class: "input", media_type: NOTE_MEDIA })).toBe(false);
    expect(isMemo({ class: "authored", media_type: "text/plain" })).toBe(false);
  });

  it("不读正文就能说的那一句", () => {
    expect(memoLine({ kind: "note", id: "a_1", hash: "h" })).toBe("记了一笔进度笔记");
    expect(memoLine({ kind: "carry", id: "a_1", hash: "h", n: 3, lease: "l_2" })).toBe("上下文已接续（第 3 次）");
    expect(memoLine({ kind: "carry", id: "a_1", hash: "h", n: 0, lease: "l_2" })).toBe("接着之前的会话做，上下文已接续");
    expect(memoLine({ kind: "carry", id: "a_1", hash: "h", n: null, lease: null })).toBe("上下文已接续");
    expect(memoWord(NOTE_MEDIA)).toBe("进度笔记");
    expect(memoWord(CARRY_MEDIA)).toBe("上下文接续");
    expect(memoWord("text/plain")).toBeNull();
  });
});

describe("说：一笔笔记", () => {
  it("各栏照记录排；“没写”与“写了空的”分得开", () => {
    const n = parseNote(JSON.stringify(NOTE))!;
    expect(n.item).toBe("解析输入");
    expect(n.state).toBe("done");
    expect(n.inFlight).toBeNull();   // 这一笔没写：沿用之前的
    expect(n.next).toEqual([]);      // 这一笔写了空的：清掉了
    expect(noteBrief(n)).toBe("「解析输入」做完 · 确认 1 条 · 没核实 1 条 · 排除 1 条 · 约束 1 条");
    const rows = noteRows(n);
    expect(rows.map((r) => r.key)).toEqual(["confirmed", "unverified", "ruled_out", "constraints", "next", "open"]);
    expect(rows[0].lines[0]).toEqual({ text: "输入是小端的 32 位长度前缀", refs: ["a_5", "a_7"] });
    expect(rows[1]).toMatchObject({ tone: "warn", lines: [{ text: "校验和是 CRC32", note: "没带依据的登记号" }] });
    expect(rows[4]).toMatchObject({ lines: [], empty: "这一笔写明：没有下一步了" });
  });

  it("只改状态的一笔、没起名的一笔、带下一步的一笔", () => {
    expect(noteBrief(parseNote(JSON.stringify({ v: 2, lease: "l_2", item: "写解码器", state: "dropped" }))!)).toBe("「写解码器」放下");
    expect(noteBrief(parseNote(JSON.stringify({ v: 2, lease: "l_2", next: ["先跑一遍样例", "再对拍"] }))!)).toBe("下一步：先跑一遍样例");
    expect(noteRows(parseNote(JSON.stringify({ v: 2, lease: "l_2", state: "doing" }))!)).toEqual([]);
  });

  it("登记时写给模型看的“为什么没核过”，上屏前换成界面的说法", () => {
    expect(whyWord("没带留档编号")).toBe("没带依据的登记号");
    expect(whyWord("a_9 不存在")).toBe("a_9 不存在");
    expect(whyWord("a_9 属于别题")).toBe("a_9 属于别的任务");
    expect(whyWord("a_9 是 authored 类（只认执行留档、材料、资料）")).toBe("a_9 是 authored 类（只认执行记录、材料、资料）");
    expect(whyWord("别的话里的留档")).toBe("别的话里的登记");
  });

  it("读不懂的回 null，栏里混进别的类型的不要", () => {
    expect(parseNote("不是 JSON")).toBeNull();
    expect(parseNote("[1,2]")).toBeNull();
    const n = parseNote(JSON.stringify({ item: 3, state: "别的", confirmed: [{ fact: "" }, "x", { fact: "真的", refs: [1, "a_1"] }], ruled_out: "不是列表", next: [1, "走这边", ""] }))!;
    expect(n).toMatchObject({ item: null, state: null, ruledOut: [], next: ["走这边"] });
    expect(n.confirmed).toEqual([{ fact: "真的", refs: ["a_1"], why: "" }]);
  });
});

describe("说：一次接续", () => {
  it("为什么换、带了什么、没装下什么", () => {
    const c = parseCarry(JSON.stringify(CARRY))!;
    expect(c).toMatchObject({ n: 2, lease: "l_2", kind: "hard", tokens: 97213, line: 96000, hasNotes: true, current: "写解码器", notes: 3, calls: 41, chars: 8123 });
    expect(c.omitted).toEqual([{ key: "activity", n: 29 }, { key: "workspace", n: 14 }, { key: "新栏", n: 2 }]);   // 0 条的不列
    expect(carryBrief(c)).toBe("上下文到了上限（当时约 9.7 万 token） · 带着 3 笔进度笔记、41 次命令的记录");
    const rows = carryRows(c);
    expect(rows.map((r) => r.key)).toEqual(["why", "carried", "items", "omitted"]);
    expect(rows[0].lines.map((l) => l.text)).toEqual(["上下文到了上限", "换之前上下文约 97,213 token（线在 96,000）"]);
    expect(rows[1].lines.map((l) => l.text)).toEqual(["3 笔进度笔记归拢出的现状", "41 次命令的记录（列出最近 12 次，其中最后 3 次带原文）", "当前事项已确认的 2 条", "新上下文开局这一段共 8,123 字"]);
    expect(rows[2].lines).toEqual([{ text: "解析输入：做完", note: "2 笔笔记" }, { text: "写解码器：在做", note: "1 笔笔记 · 停在这里" }]);
    // 认识的栏说人话；以后新加的栏照原样列出来，不吞掉
    expect(rows[3].lines.map((l) => l.text)).toEqual(["最近的命令：29 条", "工作区的文件：14 条", "新栏：2 条"]);
  });

  it("新起的会话接上：不报当时的上下文大小；一笔笔记都没有：照实说", () => {
    const start = parseCarry(JSON.stringify({ ...CARRY, carry: 0, kind: "start", trigger: { tokens: 0, line: 0 } }))!;
    expect(carryBrief(start)).toBe("新起的会话，从之前的记录接着做 · 带着 3 笔进度笔记、41 次命令的记录");
    expect(carryRows(start)[0].lines.map((l) => l.text)).toEqual(["新起的会话，从之前的记录接着做"]);
    const bare = parseCarry(JSON.stringify({ ...CARRY, mode: "mechanical", kind: "soft", carried: { ...CARRY.carried, notes: 0, items: [], omitted: {} } }))!;
    expect(carryBrief(bare)).toBe("上下文长了，记完一笔进度笔记后换的（当时约 9.7 万 token） · 没有进度笔记可带，只带了系统记下的 41 次命令");
    expect(carryRows(bare).map((r) => r.key)).toEqual(["why", "carried"]);
    expect(carryRows(bare)[1].lines[0].text).toBe("没有进度笔记可带：只有系统记下的操作");
  });

  it("读不懂的回 null", () => {
    expect(parseCarry("{")).toBeNull();
    expect(parseCarry(JSON.stringify({ carry: 1 }))).toBeNull();
  });

  it("上屏的话里没有记录的栏名与内部的名字", () => {
    const said = [
      ...noteRows(parseNote(JSON.stringify(NOTE))!), ...carryRows(parseCarry(JSON.stringify({ ...CARRY, carried: { ...CARRY.carried, omitted: { constraints: 1, confirmed: 1, ruled_out: 1, next: 1, in_flight: 1, open: 1, unverified: 1, activity: 1, pairs: 1, jobs: 1, closed: 1, others: 1, workspace: 1 } } }))!),
    ].flatMap((r) => [r.label, r.empty ?? "", ...r.lines.flatMap((l) => [l.text, l.note ?? ""])]).join("\n");
    expect(said).not.toMatch(/carry|checkpoint|ruled_out|in_flight|unverified|mechanical|topic|soft|hard|留档|账|功法|换窗|窗口/);
  });
});

/** 一个求解会话：说一句、跑两条命令、记一笔笔记；接续（第 1 次）；再说一句、跑一条命令。 */
function longRun(noteHash: string, carryHash: string) {
  seq = 0;
  const open = ev("open_problem", { title: "t" }, { actor: { kind: "human", id: "me" }, ts: 1000 });
  const lease = ev("lease", { kind: "solve", holder: "sinan" }, { ts: 2000 });
  const L = `l_${lease.seq}`;
  const note = authored(NOTE_MEDIA, noteHash, L, 2000 + 3500, `note:${L}:ab12:3#0`);
  const carry = authored(CARRY_MEDIA, carryHash, L, 2000 + 4500, `carry:${L}:1#0`);
  const items = [
    { kind: "turn", model: "m", in: 10, out: 5, cache_read: 0, cache_write: 0, stop: "tool_use", t: 500 },
    { kind: "say", text: "先看输入的格式。", t: 600 },
    { kind: "call", tool: "exec", gist: "xxd in.bin | head", id: "c1", t: 1000 }, { kind: "result", id: "c1", ok: true, gist: "00000000", t: 1100 },
    { kind: "call", tool: "exec", gist: "python parse.py", id: "c2", t: 2000 }, { kind: "result", id: "c2", ok: true, gist: "ok", t: 2100 },
    { kind: "call", tool: "checkpoint", gist: "解析输入 done", id: "c3", t: 3000 }, { kind: "result", id: "c3", ok: true, gist: "记下了", t: 3100 },
    { kind: "turn", model: "m", in: 10, out: 5, cache_read: 0, cache_write: 0, stop: "tool_use", t: 5000 },
    { kind: "say", text: "接着写解码器。", t: 5100 },
    { kind: "call", tool: "exec", gist: "python decode.py", id: "c4", t: 6000 }, { kind: "result", id: "c4", ok: true, gist: "ok", t: 6100 },
  ].map((x, i) => ({ n: i + 1, round: 1, ...x })) as ActItem[];
  const trace = buildTrace([open, lease, note, carry], { [L]: { items, anchored: null, live: false, now: null } });
  return { trace, L, note, carry };
}

describe("落在哪：工作记录、筛选、执行图", () => {
  it("接续自己占一行，把前后分成两段；笔记跟着它前面的动作走；一条不丢、不重、不换序", () => {
    const { trace } = longRun("h1", "h2");
    const story = storyOf(trace);
    const shape = story.paras.map((p) => (p.type === "work" ? `${p.human ? "你+" : ""}说${p.says.length}做${p.calls.length}附${p.extras.length}` : `${p.type}:${p.entry!.kind}`));
    expect(shape).toEqual(["你+说0做0附0", "chapter:session", "说1做3附1", "event:carry", "说1做1附0"]);
    expect(story.paras.flatMap((p) => p.items.map((x) => x.key))).toEqual(trace.entries.map((x) => x.key));
    const carry = trace.entries.find((x) => x.kind === "carry")!;
    expect(filtersOf(carry)).toEqual(["orch"]);
    expect(labelOf(carry)).toEqual({ label: "上下文接续", sub: "第 1 次" });
    const note = trace.entries.find((x) => x.kind === "file")!;
    expect(labelOf(note)).toEqual({ label: "进度笔记", sub: note.artifact });
  });

  it("执行图上接续单独成点，不并进前后的步里（哪一层都看得到）", () => {
    const { trace } = longRun("h1", "h2");
    const carry = trace.entries.find((x) => x.kind === "carry")!;
    for (const level of ["skeleton", "steps", "full"] as const) {
      const base = layoutExec(trace, new Set(), 1.6);
      const lay = layoutExec(trace, openAt(base, level), 1.6);
      const node = lay.nodes.find((n) => n.entries.includes(carry))!;
      expect(node.entries, level).toEqual([carry]);
    }
    const lay = layoutExec(trace, defaultOpen(layoutExec(trace, new Set(), 1.6)), 1.6);
    expect(lay.nodes.flatMap((n) => n.entries).filter((x) => x.kind === "carry")).toHaveLength(1);
    // 节点上写的是那句平常的话，不是登记事件体里的哈希
    const t = nodeText(lay.nodes.find((n) => n.entries.includes(carry))!);
    expect([t.kind, t.brief]).toEqual(["接续", "上下文已接续（第 1 次）"]);
  });
});

async function blobs(r: Rig) {
  const note = await r.api.putBlob(enc(NOTE));
  const carry = await r.api.putBlob(enc({ ...CARRY, carry: 1 }));
  return { note: note.hash, carry: carry.hash };
}

describe("界面：工作记录", () => {
  it("接续一行写明第几次、为什么、带了什么；笔记不用展开就看得到写的是哪个事项；动作清单里不重复列笔记", async () => {
    const r = rig();
    const vm = (await liveSession(r, "demo-7")).getState().vm!;
    const h = await blobs(r);
    const { trace, note, carry } = longRun(h.note, h.carry);
    const { container } = renderWith(r, <TaskStory data={{ trace, error: null, actErrors: {}, t0: 1000 }} vm={vm} seq={vm.seq} live={false} />);
    const line = $(container, '[data-para-type="event"][data-kind="carry"]')!;
    expect(line.textContent).toContain("上下文已接续（第 1 次）");
    await waitFor(() => expect($(line, '[data-memo-brief="carry"]')!.textContent).toBe(" · 上下文到了上限（当时约 9.7 万 token） · 带着 3 笔进度笔记、41 次命令的记录"));
    expect($(line, `[data-ref="a_${carry.seq}"]`)).not.toBeNull();
    const para = $$(container, '[data-para-type="work"]:not([data-human])')[0];
    const row = $(para, `[data-note="e${note.seq}"]`)!;
    await waitFor(() => expect(row.textContent).toBe(`进度笔记 · 「解析输入」做完 · 确认 1 条 · 没核实 1 条 · 排除 1 条 · 约束 1 条a_${note.seq}`));
    // 动作行只数动作；点开动作清单，里面是三次调用，没有笔记那一行
    expect($(para, "[data-sum]")!.textContent).toBe("已执行 2 条命令 · checkpoint 1 次");
    fireEvent.click($(para, '[data-action="para-toggle"]')!);
    await waitFor(() => expect($(para, "[data-acts]")).not.toBeNull());
    expect($$(para, "[data-acts] [data-extra]")).toHaveLength(0);
    expect(container.textContent).not.toMatch(/carry-note|carry-package|vnd\.paoding/);
  });

  it("正文取不到：那一句还在，后面不多说，也不报错", async () => {
    const r = rig();
    const vm = (await liveSession(r, "demo-7")).getState().vm!;
    const { trace } = longRun("没有这个哈希-1", "没有这个哈希-2");
    const { container } = renderWith(r, <TaskStory data={{ trace, error: null, actErrors: {}, t0: 1000 }} vm={vm} seq={vm.seq} live={false} />);
    const line = $(container, '[data-para-type="event"][data-kind="carry"]')!;
    expect(line.textContent).toContain("上下文已接续（第 1 次）");
    await new Promise((res) => setTimeout(res, 30));
    expect($(container, "[data-memo-brief]")).toBeNull();
    expect($(container, "[data-note]")!.textContent).toMatch(/^进度笔记a_\d+$/);
  });

  it("旧的步骤列表（过程一栏的兜底）也说人话", async () => {
    const r = rig();
    const pid = r.mock.demoPid;
    const { container } = renderWith(r, <TaskSteps pid={pid} seq={1_000_000} live={false} />);
    await waitFor(() => expect($(container, "[data-steps]")).not.toBeNull());
    expect(container.textContent).not.toMatch(/vnd\.paoding/);
  });
});

const view = (id: string, hash: string, media: string, size: number): ArtifactView => ({
  id, problem_id: "p", hash, size, media_type: media, class: "authored", parents: [], producer: { actor: "adapter", session: "l_2" },
  seq: Number(id.slice(2)), src: "artifact:authored", register: "叙述", exec: null,
} as unknown as ArtifactView);

describe("界面：点开一笔笔记、一次接续", () => {
  it("笔记：各栏按平常的话排开，仍是“模型撰写”的样式，进不了证据框；原始记录点了才取", async () => {
    const r = rig();
    const h = await blobs(r);
    const { container } = renderWith(r, <MemoCard a={view("a_12", h.note, NOTE_MEDIA, 300)} />);
    const card = await waitFor(() => { const c = $(container, '[data-memo="note"]'); expect(c).not.toBeNull(); return c!; });
    expect(card.getAttribute("data-register")).toBe("narrative");
    expect($(card, ".reg-label")!.textContent).toBe("模型撰写");
    expect($(container, '[data-register="evidence"]')).toBeNull();
    expect($(card, ".memo-h")!.textContent).toBe("进度笔记「解析输入」做完");
    expect($$(card, "[data-memo-row]").map((x) => x.getAttribute("data-memo-row"))).toEqual(["confirmed", "unverified", "ruled_out", "constraints", "next", "open"]);
    expect($(card, '[data-memo-row="confirmed"]')!.textContent).toBe("已确认（依据核过）输入是小端的 32 位长度前缀a_5、a_7");
    expect($(card, '[data-memo-row="unverified"]')!.textContent).toBe("没核实的说法（不当事实用）校验和是 CRC32（没带依据的登记号）");
    expect($(card, '[data-memo-row="unverified"]')!.getAttribute("data-tone")).toBe("warn");
    expect($(card, '[data-memo-row="next"]')!.textContent).toBe("下一步这一笔写明：没有下一步了");
    expect($(card, ".memo-foot")!.textContent).toContain("a_12 · 会话登记 · 不能作证据");
    const raw = $(card, '[data-action="show-output"]')!;
    expect(raw.textContent).toBe("显示原始记录（300 字节）");
    fireEvent.click(raw);
    await waitFor(() => expect($(card, "pre.output")!.textContent).toContain('"ruled_out"'));
  });

  it("接续：写明是系统拼的、为什么换、带了什么、没装下什么；开局那段话收着，点开才看", async () => {
    const r = rig();
    const h = await blobs(r);
    const { container } = renderWith(r, <MemoCard a={view("a_40", h.carry, CARRY_MEDIA, 9000)} />);
    const card = await waitFor(() => { const c = $(container, '[data-memo="carry"]'); expect(c).not.toBeNull(); return c!; });
    expect($(card, ".memo-h")!.textContent).toBe("上下文已接续（第 1 次）l_2");
    // 这一份是系统拼的：仍是叙述的样式（不是证据），标签照实写
    expect(card.getAttribute("data-register")).toBe("narrative");
    expect($(card, ".reg-label")!.textContent).toBe("系统拼接");
    expect($$(card, "[data-memo-row]").map((x) => x.getAttribute("data-memo-row"))).toEqual(["why", "carried", "items", "omitted"]);
    expect(card.textContent).toContain("这一段是系统按操作记录与进度笔记拼出来的，没有调用模型");
    const opening = $(card, "[data-memo-opening]") as HTMLDetailsElement;
    expect(opening.open).toBe(false);
    expect($(opening, "summary")!.textContent).toMatch(/^看新上下文开局拿到的那段话（\d+ 字）$/);
    expect($(opening, "pre")!.textContent).toContain("# ⑧ 接续（第 2 次）");
  });

  it("读不懂或取不到：退回原来的卡片（叙述样式、正文点了才取）", async () => {
    const r = rig();
    const junk = await r.api.putBlob(new TextEncoder().encode("不是 JSON"));
    const a = renderWith(r, <MemoCard a={view("a_3", junk.hash, NOTE_MEDIA, 9)} />);
    await waitFor(() => expect($(a.container, '[data-register="narrative"][data-artifact="a_3"]')).not.toBeNull());
    expect($(a.container, "[data-memo]")).toBeNull();
    expect($(a.container, '[data-action="show-output"]')!.textContent).toBe("显示正文（9 字节）");
    cleanup();
    const b = renderWith(r, <MemoCard a={view("a_4", "没有这个哈希-3", CARRY_MEDIA, 9)} />);
    await waitFor(() => expect($(b.container, '[data-register="narrative"][data-artifact="a_4"]')).not.toBeNull());
    expect($(b.container, "[data-memo]")).toBeNull();
  });
});
