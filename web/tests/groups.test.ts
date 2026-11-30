// 分组规则（model/groups.ts）：过程列表、会话活动面板与执行图共用。两层——步、连续同类；
// 性质：不管条目怎么排，分完组按序接起来与输入逐条相同（不丢、不重、不换序）。
import { describe, expect, it } from "vitest";
import type { ActItem } from "../src/api/activity-types";
import type { Event } from "../src/api/types";
import type { Atom } from "../src/model/groups";
import { group, headline, itemsOf, MIN_RUN, programOf, sigOf, sigParts, stepsOf, unitsOf } from "../src/model/groups";
import { buildTrace, entryAtom, flagsOf } from "../src/model/trace";
import { rng } from "./helpers";

/** 测试用的条目：一个字母一种。T=模型调用 K=思考 S=自述 r/c/x=调用（Read、cat、别的）B=出错的 Read L=零散 X=停在上限的模型调用
 *  a=事件账来的执行（不知道哪次模型调用发起的）。 */
type It = { id: number; ch: string };
const ATOM: Record<string, Atom> = {
  T: { role: "head", plain: true }, K: { role: "head", plain: true }, X: { role: "head", plain: false },
  S: { role: "say", plain: true },
  r: { role: "call", sig: "Read", plain: true }, c: { role: "call", sig: "exec:cat", plain: true }, x: { role: "call", sig: "x", plain: true },
  B: { role: "call", sig: "Read", plain: false },
  a: { role: "call", sig: "shell:curl", plain: true, alone: true },
  L: { role: "loose", plain: true },
};
const mk = (s: string): It[] => [...s].map((ch, id) => ({ id, ch }));
const atom = (x: It) => ATOM[x.ch];
const shape = (s: string, min = MIN_RUN) => group(mk(s), atom, min).map((u) => (u.type === "run" ? `[${u.run.items.map((x) => x.ch).join("")}]` : u.step.items.map((x) => x.ch).join(""))).join(" ");

describe("第一层：步", () => {
  it("头（思考、模型调用）攒到第一个身（自述、调用）；身之后再来头就是新的一步", () => {
    const steps = (s: string) => stepsOf(mk(s), atom).map((p) => p.items.map((x) => x.ch).join(""));
    expect(steps("TKSr")).toEqual(["TKSr"]);                  // adapter 的 fold 次序：turn、思考、自述、调用
    expect(steps("KTSr")).toEqual(["KTSr"]);                  // 回放与假后端：思考在 turn 前面
    expect(steps("TKTSTr")).toEqual(["TKTS", "Tr"]);          // 一个内容块一条 assistant 消息
    expect(steps("TrTrKTr")).toEqual(["Tr", "Tr", "KTr"]);
    expect(steps("TrrST")).toEqual(["TrrS", "T"]);            // 一次模型调用发起两次工具调用；结尾只有头的一步
    expect(steps("")).toEqual([]);
    expect(steps("aaTaxa")).toEqual(["a", "a", "Ta", "x", "a"]); // 事件账来的执行一次一步；前面有头就带上头
  });

  it("零散条目（人的操作、交付、会话起止……）自己成一步，并把前后切开", () => {
    const steps = stepsOf(mk("TLrT"), atom);
    expect(steps.map((p) => p.items.map((x) => x.ch).join(""))).toEqual(["T", "L", "r", "T"]);
    expect(steps.map((p) => p.loose)).toEqual([false, true, false, false]);
  });

  it("可并的步才有签名：有调用、没有自述、都平常、各次调用同一签名", () => {
    const sig = (s: string) => stepsOf(mk(s), atom).map((p) => p.sig);
    expect(sig("Tr")).toEqual(["Read"]);
    expect(sig("Trr")).toEqual(["Read"]);
    expect(sig("TSr")).toEqual([null]);       // 有自述
    expect(sig("TB")).toEqual([null]);        // 调用出错
    expect(sig("Xr")).toEqual([null]);        // 模型调用停在上限
    expect(sig("Trc")).toEqual([null]);       // 两种调用
    expect(sig("TK")).toEqual([null]);        // 没有调用
  });
});

describe("第二层：连续同类", () => {
  it("连着十次读文件并成一组；中间夹着思考照并；前后的别的步不动", () => {
    expect(shape(`TSx${"Tr".repeat(4)}KTr${"Tr".repeat(5)}TSx`)).toBe(`TSx [${"Tr".repeat(4)}KTr${"Tr".repeat(5)}] TSx`);
  });

  it("不够三次不并；阈值按调用次数算（一步两次调用算两次）", () => {
    expect(shape("TrTr")).toBe("Tr Tr");
    expect(shape("TrTrTr")).toBe("[TrTrTr]");
    expect(shape("TrrTr")).toBe("[TrrTr]");
    expect(shape("TrTr", 2)).toBe("[TrTr]");
  });

  it("出错的调用、自述、停在上限的模型调用、零散条目、别的签名都打断一组，并且自己单独成条", () => {
    expect(shape("TrTrTrTBTrTrTr")).toBe("[TrTrTr] TB [TrTrTr]");
    expect(shape("TrTrTrTSrTrTr")).toBe("[TrTrTr] TSr Tr Tr");
    expect(shape("TrTrTrXrTrTr")).toBe("[TrTrTr] Xr Tr Tr");
    expect(shape("TrTrTrLTrTrTr")).toBe("[TrTrTr] L [TrTrTr]");
    expect(shape("TrTrTrTcTcTc")).toBe("[TrTrTr] [TcTcTc]");
    expect(shape("TrTcTrTcTrTc")).toBe("Tr Tc Tr Tc Tr Tc");
  });

  it("性质：任意次序的条目，分组后按序接起来与输入逐条相同；每一组都够数、同签名、全平常；组是极大的", () => {
    const next = rng(20261201);
    const letters = "TTTKSrrrrccxBLXaa";
    for (let n = 0; n < 400; n++) {
      const len = Math.floor(next() * 60);
      const items = mk(Array.from({ length: len }, () => letters[Math.floor(next() * letters.length)]).join(""));
      const units = group(items, atom);
      expect(units.flatMap(itemsOf)).toEqual(items);
      const steps = stepsOf(items, atom);
      expect(steps.flatMap((p) => p.items)).toEqual(items);
      for (const p of steps) expect([...p.head, ...p.says, ...p.calls].sort((a, b) => a.id - b.id)).toEqual(p.loose ? [] : p.items);
      units.forEach((u, i) => {
        if (u.type !== "run") return;
        expect(u.run.calls.length).toBeGreaterThanOrEqual(MIN_RUN);
        expect(u.run.items.every((x) => atom(x).plain && atom(x).role !== "say" && atom(x).role !== "loose")).toBe(true);
        expect(new Set(u.run.calls.map((x) => atom(x).sig))).toEqual(new Set([u.run.sig]));
        for (const side of [units[i - 1], units[i + 1]]) if (side?.type === "step") expect(side.step.sig).not.toBe(u.run.sig);
      });
      // 幂等地再切一次：步的切法只看条目，不看上一次的结果
      expect(unitsOf(steps).flatMap(itemsOf)).toEqual(items);
    }
  });
});

describe("签名与摘要", () => {
  it("程序名：跳过环境变量与 sudo，取文件名部分；签名与拆回", () => {
    expect(["cat a.py", "  /usr/bin/python3 -m pytest", "FOO=1 BAR=2 sudo env make test", "", "cd /x && ls"].map(programOf)).toEqual(["cat", "python3", "make", "", "cd"]);
    expect(sigOf("Read", null)).toBe("Read");
    expect(sigOf("exec", "sed -n 1,3p a")).toBe("exec:sed");
    expect(sigOf("exec", "")).toBe("exec");
    expect(sigParts("exec:sed")).toEqual({ tool: "exec", program: "sed" });
    expect(sigParts("Read")).toEqual({ tool: "Read", program: null });
  });

  it("一行摘要：命令取首行；思考取首句；小数点、省略号后面不是句末", () => {
    expect(headline("\n\ngit stash && python - <<'PY'\nprint(1)\nPY")).toBe("git stash && python - <<'PY'");
    expect(headline("先看 3.10 的文档。再试。", true)).toBe("先看 3.10 的文档。");
    expect(headline("Check v1.2 first. Then run.", true)).toBe("Check v1.2 first.");
    expect(headline("没有句号的一行\n第二行", true)).toBe("没有句号的一行");
    expect(headline("x".repeat(500)).length).toBe(240);
    expect(headline("")).toBe("");
  });
});

describe("轨迹条目的标记与分组视图", () => {
  let seq = 0;
  const ev = (kind: string, body: Record<string, unknown>, actor: Partial<Event["actor"]> = {}): Event => {
    seq++;
    return { v: 1, seq, problem_id: "p", ts: seq * 1000, actor: { kind: "sinan", id: "sinan", ...actor } as Event["actor"], kind, body, idem_key: `k${seq}`, prev_hash: "", hash: "" } as unknown as Event;
  };

  it("执行留档里的截断与退出码带到那次调用上；出错、被截断、到上限、异常结束、人的操作各有标记", () => {
    seq = 0;
    const lease = ev("lease", { kind: "solve" });
    const L = `l_${lease.seq}`;
    const cut = ev("register_artifact", { class: "exec", producer: { session: L }, exec: { tool: "shell", command: "pytest", exit_code: 1, truncated: true } }, { kind: "executor", id: "x" });
    const hint = ev("hint", { text: "只看一个文件" }, { kind: "human", id: "me" });
    const items: ActItem[] = [
      { n: 1, round: 1, kind: "turn", model: "m", in: 1, out: 1, cache_read: 0, cache_write: 0, stop: "max_tokens" },
      { n: 2, round: 1, kind: "call", tool: "exec", gist: "pytest", id: "a" },
      { n: 3, round: 1, kind: "result", id: "a", ok: false, gist: "E", artifact: `a_${cut.seq}` },
      { n: 4, round: 1, kind: "turn", model: "m", in: 1, out: 1, cache_read: 0, cache_write: 0, stop: "refusal" },
      { n: 5, round: 1, kind: "call", tool: "Read", gist: "a.py", id: "b" },
      { n: 6, round: 1, kind: "end", ok: false, gist: "error" },
    ];
    const tr = buildTrace([lease, cut, hint], { [L]: { items, anchored: null, live: false, now: null } });
    const by = (f: (k: string) => boolean) => tr.entries.filter((x) => f(x.key));
    const [t1, call, t2, read, end] = by((k) => k.startsWith(`${L}#`));
    expect(call).toMatchObject({ truncated: true, exit: 1, state: "bad" });
    expect(flagsOf(call)).toEqual(["failed", "truncated"]);
    expect(flagsOf(t1)).toEqual(["cut"]);
    expect(flagsOf(t2)).toEqual(["refused"]);
    expect(flagsOf(read)).toEqual(["gone"]);                  // 会话已结束，没等到结果
    expect(flagsOf(end)).toEqual(["abnormal"]);
    expect(flagsOf(tr.entries.find((x) => x.ev?.kind === "hint")!)).toEqual(["human"]);
    expect(flagsOf(tr.entries.find((x) => x.ev?.kind === "lease")!)).toEqual([]);
    expect(entryAtom(call)).toEqual({ role: "call", sig: "exec:pytest", plain: false }); // 有活动可对：不是 alone
    expect(entryAtom(read)).toEqual({ role: "call", sig: "Read", plain: false });
    expect(entryAtom(t1)).toEqual({ role: "head", plain: false });
    expect(entryAtom(end).role).toBe("loose");
    expect(entryAtom(tr.entries.find((x) => x.ev?.kind === "hint")!).role).toBe("loose");
  });

  it("严格道（没有活动、只有事件）：事件来的执行留档同样按“工具:程序名”并组", () => {
    seq = 0;
    const lease = ev("lease", { kind: "explore" });
    const L = `l_${lease.seq}`;
    const arts = ["curl -s :8080/a", "curl -s :8080/b", "curl -s :8080/c", "nmap -p 1-100 q1"].map((command) => ev("register_artifact", { class: "exec", producer: { session: L }, exec: { tool: "shell", command, exit_code: 0, truncated: false } }, { kind: "executor", id: "x" }));
    const tr = buildTrace([lease, ...arts], {});
    const units = group(tr.sessions[0].rounds[0].entries, entryAtom);
    expect(units.map((u) => (u.type === "run" ? `${u.run.sig}×${u.run.calls.length}` : u.step.items.length))).toEqual([1, "shell:curl×3", 1]);
  });
});
