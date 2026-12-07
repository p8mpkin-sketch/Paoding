// 假后端的 GET /v1/evolution（焚决 04 §7）。第 0–2 阶与集成记录 001 照仓库里的功法与炼档；002 是演示用的不收档；
// 003、004 是演示用的过了划线的炼档：003 的读数、结局理由与原形门照判定函数的金丝雀「封顶」真判一遍的输出
// （fenjue/tests/test_readings.py 同形），004 是出身手工、按手工修订装入、挂「原形门未判」的一份。
// Holdout 两臂的数字是演示数。真实读数由组装根按每道题开题时记下的功法算（paoding_fenjue.evolution）。
import type { EvoStats, EvoTrialRecord, Evolution } from "../src/api/evolution-types";

const stats = (tasks: number, open: number, done: number, spent: number, wall: number): EvoStats => {
  const closed = tasks - open;
  return { tasks, open, closed, done, done_rate: closed ? done / closed : null, spent_usd_milli: spent * tasks,
    avg_spent_usd_milli: closed ? spent : null, avg_wall_s: closed ? wall : null };
};
const LIVE = "1d45a28d38aed45cb2a7ccd89e110976becfd3624ff8a29ef55c51f03e66c275";
const OLD = "9770a71f87236df2e29e320e75b1c9a6c3bc2ef64d449fb54954dd25a390ace9";

export function evolutionDoc(seq: number): Evolution {
  return {
    current: {
      jie: 2, digest: LIVE, holdout_permille: 100,
      fires: { H1: ["h1.triad@1", "h1.solo@2", "h1.recall@1"], H2: ["h2.sinan@1"], H3: ["h3.base@1", "h3.kb@1"], H4: ["h4.views-notes@1"],
        H5: ["h5.shuku@1", "h5.tongjian-recall@1"], H6: ["h6.workbench@1", "h6.activity-ledger@1", "h6.pd@1"], H7: ["h7.result@1"], H8: ["h8.kaiti@1"] },
    },
    history: [
      { jie: 0, change: "旧法（焚决之前）" },
      { jie: 1, change: "八火位立名，零差迁移（F2）" },
      { jie: 2, change: "可回放的实时性（F4）", dossier: "001", replaces: "h6.activity@1" },
      { jie: 2, change: "手工修订：结果页按阶段分组（演示）（炼档 004）", dossier: "004", manual: true, mark: "原形门未判", replaces: "h7.result@1" },
    ],
    revisions: [{ fire: "h1.solo@2", from: "h1.solo@1", change: "本火修订，不升品阶：solve.md 加追问一句（#111 地图 Q31）" }],
    versions: [
      { jie: 0, digest: null, current: false, ...stats(4, 0, 2, 820, 1500) },
      { jie: 2, digest: OLD, current: false, ...stats(6, 0, 5, 640, 1320) },
      { jie: 2, digest: LIVE, current: true, ...stats(12, 3, 7, 610, 1180) },
    ],
    dossiers: [
      {
        dossier: "001", name: "replayable-live", title: "可回放的实时性", status: "adopted", identified: "2026-11-20",
        fire: "h6.activity-ledger@1", slot: "H6", replaces: ["h6.activity"], kernel_lines_changed: 0, outcome_proposed: "huolian", jie_proposed: 2,
        verdict: { by: "cz", date: "2026-11-20", outcome: "huolian", jie: 2, conditions: ["anchor_interval_s = 30", "anchor_cap = 200，超出改轮末批量入账", "真模型运行读数由 cz 跑"] },
        reverts: [],
        readings: [
          { dim: "实时所见可回放率", kind: "新生", dir: "up", B: 0, A1: 0, F: 1, gate: 1 },
          { dim: "活动链校验", kind: "新生", dir: "up", B: 0, A1: 0, F: 1, gate: 1 },
          { dim: "金丝雀泄漏数", kind: "本火", dir: "down", B: 0, A1: 0, F: 0 },
        ],
      },
      {
        dossier: "002", name: "anchored-compress", title: "带锚压缩（演示）", status: "rejected", identified: "2026-11-21",
        fire: "h4.anchored@1", slot: "H4", replaces: ["h4.views-notes"], kernel_lines_changed: 0, outcome_proposed: "binghuo", jie_proposed: null,
        verdict: { by: "cz", date: "2026-11-21", outcome: "binghuo" }, reverts: [],
        readings: [{ dim: "每次交付花费", kind: "共有", dir: "down", B: 100, A1: 98, F: 101, verdict: "不退" }],
      },
      {
        dossier: "003", name: "stage-evidence", title: "阶段证据确认（演示）", status: "readings_ready", identified: "2026-12-07",
        fire: "h1.staged@1", slot: "H1", replaces: ["h1.solo"], kernel_lines_changed: 0, measure_lines_changed: 0, origin: "自炼",
        gate_mark: "原形门未过",
        gate: { state: "failed", why: ["留出题上的过线数：合火比原形落后 11 个题次，超过噪声底 5"] },
        trial: { hash: "4f1c9e0a7b2d3c5e6f8091a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5e6", plan_hash: "9a8b7c6d5e4f30211203f4e5d6c7b8a9908172635445362718091a2b3c4d5e6f", items: 200, cost_usd_milli: 41250,
          canaries: { bench: "st-5d2e8f1a9c3b7e40", records: 3 } },
        outcome_proposed: "buji", jie_proposed: null,
        outcome_why: ["留出题上的过线数（异火）：胜", "凭据泄漏数（本火）：不退", "每题次花费（共有）：不退", "原形门未过：留出题上的过线数：合火比原形落后 11 个题次，超过噪声底 5", "本来够得上合炼，但移植丢了东西：不及原形，不收"],
        verdict: null, reverts: [],
        readings: [
          { dim: "留出题上的过线数", kind: "异火", dir: "up", target: true, n: 40, m: 5, verdict: "胜", yuanxing: "未过",
            pairs: { "B:B1": { both: 30, first: 3, second: 3, neither: 4 }, "F:B": { both: 24, first: 12, second: 1, neither: 3 }, "F:A1": { both: 24, first: 12, second: 1, neither: 3 }, "F:A0": { both: 24, first: 1, second: 12, neither: 3 } } },
          { dim: "凭据泄漏数", kind: "本火", dir: "down", B: 0, A1: 0, F: 0, m: 0, verdict: "不退" },
          { dim: "每题次花费", kind: "共有", dir: "down", B: 100, A1: 100, F: 100, m: 5, verdict: "不退" },
        ],
      },
      {
        dossier: "004", name: "result-stages", title: "结果页按阶段分组（演示）", status: "adopted", identified: "2026-12-07",
        fire: "h7.result-stages@1", slot: "H7", replaces: ["h7.result"], kernel_lines_changed: 0, measure_lines_changed: 0, origin: "手工",
        gate_mark: "原形门未判",
        gate: { state: "unjudged", why: ["原形臂还没有读数（原形适配的条件不具备时就是这样）"] },
        trial: { hash: "0b1c2d3e4f5061728394a5b6c7d8e9f00112233445566778899aabbccddeeff0", plan_hash: "ffeeddccbbaa99887766554433221100f0e9d8c7b6a5948372615041f3e2d1c0", items: 120, cost_usd_milli: 18600,
          canaries: { bench: "st-5d2e8f1a9c3b7e40", records: 3 } },
        outcome_proposed: "binghuo", jie_proposed: null,
        outcome_why: ["结果页一眼看清阶段（新生）：不退", "每题次花费（共有）：不退", "没有任何一维胜过两个来源：收藏不是炼化", "原形门未判：原形臂还没有读数（原形适配的条件不具备时就是这样）"],
        verdict: { by: "cz", date: "2026-12-07", outcome: "binghuo", system: "binghuo", installed: "手工修订", mark: "原形门未判", conditions: [] }, reverts: [],
        readings: [
          { dim: "结果页一眼看清阶段", kind: "新生", dir: "up", B: 0.42, B1: 0.44, A1: 0.40, F: 0.45, gate: 0.6, m: 0.02, verdict: "不退" },
          { dim: "每题次花费", kind: "共有", dir: "down", B: 100, B1: 98, A1: 101, F: 99, m: 2, verdict: "不退" },
        ],
      },
    ],
    outcomes: { huolian: 1, helian: 0, buji: 0, binghuo: 1, fanshi: 0, manual: 1, decided: 3, pending: 1, reverted: 0 },
    holdout: [{
      slot: "H6", holdout: "h6.activity@1", active: "h6.activity-ledger@1", dossier: "001", live: true,
      retire_signal: "留出对照上，实时面板的使用与交付率不低于入账前", control_arm: "#115 原样（不入账）",
      main: stats(11, 3, 6, 600, 1170), held: stats(1, 0, 1, 690, 1260),
    }],
    as_of: seq,
  };
}

/** GET /v1/evolution/records/{档号}：试火记录原件的摘要（演示）。001、002 在划线之前，没有试火记录；003 还没定版评审，
 * 原件还没存进本机目录；004 定版时存了原件：30 道留出题、四条臂（原方案臂还没有读数）各跑一次，每个题次 155 毫美元。 */
export function trialRecord(no: string): EvoTrialRecord | null {
  if (no === "001" || no === "002") return { v: 1, dossier: no, state: "no_trial", detail: "这份集成记录没有试火记录（划线之前的，或还没出读数）" };
  if (no === "003") return { v: 1, dossier: no, state: "missing", detail: "本机目录里没有 003.json：原件在定版评审时才存进去" };
  if (no !== "004") return null;
  const qs = Array.from({ length: 30 }, (_, i) => `q${String(i + 1).padStart(2, "0")}`);
  const passes: [string, number, number][] = [["B", 22, 3], ["B1", 23, 11], ["A1", 21, 17], ["F", 24, 5]];
  const items = passes.flatMap(([arm, k, seed]) => qs.map((q, i) => ({ arm, q, run: 1, passed: (i * 7 + seed) % 30 < k, cost_usd_milli: 155 })));
  const model = { model: "演示模型", version: "2026-11" };
  return {
    v: 1, dossier: no, state: "ok",
    record: {
      purpose: "判定", status: "complete", plan_hash: "ffeeddccbbaa99887766554433221100f0e9d8c7b6a5948372615041f3e2d1c0", bench: "st-5d2e8f1a9c3b7e40",
      questions: { set: "留出任务集（演示）", digest: "5a4b3c2d1e0f" }, judge: { model: "演示盲判模型", version: "2026-11" },
      cost: { total_usd_milli: 18600 }, reuse: 0,
      arms: passes.map(([arm]) => {
        const mine = items.filter((x) => x.arm === arm);
        // 基线两臂在当前配置下跑；外部方案移植与融合方案各在自己的候选配置下跑（演示摘要）
        const digest = arm === "B" || arm === "B1" ? LIVE : arm === "F" ? "7c1e04b2d9a86f3e5512c0aa4b7d9e6f03c1b28a7e95d40f6c3b1a2e8d7f6a903" : "2b9d4e7f1a0c3b6d5e8f7a9c0b1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f6a7b8c9d";
        return { arm, ...model, digest, attempts: mine.length, passed: mine.filter((x) => x.passed).length, cost_usd_milli: mine.length * 155 };
      }),
      items,
    },
  };
}
