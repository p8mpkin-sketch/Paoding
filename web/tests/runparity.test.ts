// 假后端与内核的状态对照（执行模型重做 17 §9.1；1f）。
// 状态条只认服务端给的 run；网页的测试都跑在假后端上，假后端里那份 run_state、/work 是内核（graph/work.py）的镜像。
// 夹具是内核把一道做到做完为止的任务走遍七种状态时逐步录下的（tools/record_run_parity.py）：同一串事件喂给假后端，
// 每一步的 run 与人的待办都要与内核一样。内核的规则改了就重录，这里会指出假后端哪里要跟着改。
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { Event, RunState } from "../src/api/types";
import { rig } from "./helpers";

type Step = { pid: string; seq: number; what: string; run: RunState | null; human: Record<string, unknown>[] };
type Fx = { problems: { pid: string; as?: string; events: Event[] }[]; steps: Step[] };
const fx = JSON.parse(readFileSync(join(process.cwd(), "tests", "fixtures", "run-parity.json"), "utf8")) as Fx;

describe("假后端的 run 与内核逐步相同", () => {
  it("夹具走遍了七种状态、四种停的原因与“有申请等你批”", () => {
    const states = new Set(fx.steps.map((s) => s.run?.state));
    expect([...states].sort()).toEqual(["asked", "delivered", "exhausted", "halted", "retrying", "scheduling", "working"]);
    expect(new Set(fx.steps.flatMap((s) => (s.run?.axis ? [s.run.axis] : [])))).toEqual(new Set(["usd_milli", "tokens", "wall_s"]));
    expect(new Set(fx.steps.flatMap((s) => (s.run?.outcome ? [s.run.outcome] : [])))).toEqual(new Set(["partial", "blocked"]));
    expect(fx.steps.some((s) => s.run?.requests_pending)).toBe(true);
  });

  it("同一串事件喂进去：每一步的状态与人的待办都与内核一样", async () => {
    const r = rig();
    for (const p of fx.problems) {
      const name = p.as ?? p.pid;
      const pid = `parity-${name}`;
      // 内核的编号（前缀_序号）换成假后端的：假后端的序号在各题之间全局递增；题号换成这里的题号
      const seqOf = new Map<number, number>();
      const remap = (x: unknown): unknown => {
        if (typeof x === "string") {
          if (x === p.pid) return pid;
          const m = /^([a-z]+)_(\d+)$/.exec(x);
          return m && seqOf.has(Number(m[2])) ? `${m[1]}_${seqOf.get(Number(m[2]))}` : x;
        }
        if (Array.isArray(x)) return x.map(remap);
        if (x && typeof x === "object") return Object.fromEntries(Object.entries(x).map(([k, v]) => [k, remap(v)]));
        return x;
      };
      for (const e of p.events) {
        const ev = r.mock.append(pid, remap(e.actor) as Event["actor"], e.kind, remap(e.body) as Record<string, unknown>);
        seqOf.set(e.seq, ev.seq);
      }
      for (const step of fx.steps.filter((s) => s.pid === name)) {
        const at = seqOf.get(step.seq)!;
        const st = await r.api.status(pid, at);
        const human = (await r.api.work(pid, at)).items.filter((w) => w.kind === "human");
        // halted 带的是叫停那条事件的序号：数字，也换成假后端的
        const want = step.run && step.run.seq !== undefined ? { ...(remap(step.run) as RunState), seq: seqOf.get(step.run.seq) } : remap(step.run);
        expect({ what: step.what, run: st.run ?? null }).toEqual({ what: step.what, run: want });
        expect({ what: step.what, human }).toEqual({ what: step.what, human: remap(step.human) });
        // 状态条的钟在账本里，与 run 同在同不在
        expect((await r.api.budget(pid, at)).run_clock === undefined, step.what).toBe(st.run === undefined);
      }
    }
  });
});
