// 假服务里的方案分析：只回放 scripts/analysis_mock.py 用引擎在验收夹具上真跑、再经 analysis_hub 读出的应答
// （mock/analyses.json），不另写一份引擎。提交三次确认时做与 analysis_hub 同口径的几项校验，收下后标“已提交”。
import RECORDED from "./analyses.json" with { type: "json" };
import type { AnDecision, AnSubmitted, AnalysesView, AnalysisDetail, BangView } from "../src/api/analysis-types";

type Res = { status: number; body: unknown };
const err = (status: number, code: string, detail: string): Res => ({ status, body: { ok: false, code, detail } });

const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T;
const HEAD = /【决定\s*v1】\s*闸点\s*([123])/;

const GATE_ZH: Record<string, string> = { G1: "第 1 次确认", G2: "第 2 次确认", G3: "第 3 次确认" };
const IDS = (val: string) => (val === "无" ? [] : val.split(/[，,、\s]+/).filter(Boolean));
const MAX_CHARS = 2000; // 内核的追问上限（graph FOLLOW_UP_MAX），与 analysis_hub 同

/** 与引擎 decision.parse 同形的最小解析：认三次确认的关键字，读不懂的行原样列出。 */
function parseBlock(block: string, want: AnDecision["gate"]): { dec: AnDecision } | { error: [string, string] } {
  const lines = block.split("\n");
  const at = lines.findIndex((l) => HEAD.test(l));
  if (at < 0) return { error: ["no_block", "正文里没有【决定 v1】闸点 N 这一行"] };
  const gate = `G${HEAD.exec(lines[at])![1]}` as AnDecision["gate"];
  if (gate !== want) return { error: ["wrong_gate", `决定块写的是${GATE_ZH[gate]}，现在等的是${GATE_ZH[want]}`] };
  const out: AnDecision = { v: 1, gate };
  const bad: string[] = [];
  const ids = (k: "pick" | "confirm" | "drop" | "to_implementation", line: string, val: string) => {
    const xs = IDS(val);
    if (xs.some((x) => !/^C\d+$/.test(x))) bad.push(line); else out[k] = [...((out[k] as string[] | undefined) ?? []), ...xs];
  };
  for (const raw of lines.slice(at + 1)) {
    const line = raw.trim();
    if (!line) continue;
    const [k, v] = line.split(/[：:](.*)/s);
    const val = (v ?? "").trim();
    if (gate === "G1" && k === "选") ids("pick", line, val);
    else if (gate === "G2" && k === "确认") ids("confirm", line, val);
    else if (gate === "G2" && k === "放弃") ids("drop", line, val);
    else if (gate === "G3" && k === "交实现线") ids("to_implementation", line, val);
    else if (gate === "G3" && k === "存入资料库") out.library_import = !["无", "没有", "none", "-", "—", "否", "不"].includes(val);
    else if (gate !== "G1" && k === "退回") {
      if (/^闸点\s*[12]$/.test(val)) out.back = [...(out.back ?? []), val.replace(/\s/g, "")];
      else { const xs = IDS(val); if (xs.some((x) => !/^C\d+$/.test(x))) bad.push(line); else out.back = [...(out.back ?? []), ...xs]; }
    } else if (k === "排除" || (gate === "G3" && k === "搁置")) {
      // 排除必须附理由；搁置的理由可以不写（引擎 decision._with_why）
      const key = k === "排除" ? "exclude" : "hold";
      const rows = val === "无" ? [] : val.split(/[；;]|(?<=[）)])\s*[，,、]\s*/).map((p) => p.trim()).filter(Boolean).map((p) => /^(C\d+)\s*(?:[（(](.*)[）)])?$/.exec(p));
      if (rows.some((r) => !r || (key === "exclude" && !r[2]))) bad.push(line);
      else out[key] = [...(out[key] ?? []), ...rows.map((r) => (r![2] ? { candidate: r![1], why: r![2].trim() } : { candidate: r![1] }))];
    } else if (gate !== "G3" && k === "改") {
      const m = /^(C\d+(?:\.\w+)+)\s*=\s*(.+)$/.exec(val);
      if (!m) bad.push(line); else out.edit = [...(out.edit ?? []), { pointer: m[1], value: m[2].trim() }];
    } else if (k === "备注") out.note = out.note ? `${out.note}\n${val}` : val;
    else bad.push(line);
  }
  if (bad.length) return { error: ["unparsed", `这几行没读懂：${bad.join("；")}`] };
  return { dec: out };
}

/** 引擎 cuiyi.apply_edit 的口径：只改核心机制里已有的字符串栏。 */
function editable(masked: unknown, path: string[]): boolean {
  let node: unknown = masked;
  for (const part of path) {
    if (Array.isArray(node)) node = /^\d+$/.test(part) ? node[Number(part)] : undefined;
    else if (node && typeof node === "object") node = (node as Record<string, unknown>)[part];
    else return false;
  }
  return typeof node === "string";
}

/** 第 2 次确认：与 analysis_hub._check_g2 同口径（没有 Schema 那一道，只核长度上限里最紧的一句话 80 字）。 */
function checkG2(d: AnalysisDetail, dec: AnDecision): [string, string] | null {
  const picked = d.picked;
  const confirm = dec.confirm ?? [], drop = (dec.drop ?? []) as string[];
  const back = (dec.back ?? []) as string[];
  const backC = back.filter((b) => b.startsWith("C")), toGate = back.filter((b) => !b.startsWith("C"));
  const unknown = [...new Set([...confirm, ...drop, ...backC])].filter((x) => !picked.includes(x)).sort();
  if (unknown.length) return ["unknown_candidate", `没有选中的候选 ${unknown.join(", ")}`];
  if (toGate.some((b) => b !== "闸点1")) return ["bad_back", "第 2 次确认只能整个退回到第 1 次确认"];
  if (toGate.length) return confirm.length || drop.length || backC.length || dec.edit?.length ? ["back_alone", "退回第 1 次确认时，这一次不再逐个确认、改或放弃"] : null;
  const named = [...confirm, ...drop, ...backC];
  const twice = [...new Set(named.filter((c, i) => named.indexOf(c) !== i))].sort();
  if (twice.length) return ["two_ways", `同一个候选只能有一种去向：${twice.join(", ")}`];
  const undecided = picked.filter((c) => !named.includes(c));
  if (undecided.length) return ["undecided", `还没有决定：${undecided.join(", ")}（确认、退回重做或放弃）`];
  for (const cid of confirm) {
    const u = d.essences.find((e) => e.candidate === cid)?.undistilled;
    if (u) return ["undistilled", `${cid} 提炼不出（${u}），不能确认：请退回重做或放弃`];
  }
  for (const e of dec.edit ?? []) {
    const m = /^(C\d+)\.essence\.(.+)$/.exec(e.pointer);
    if (!m || !confirm.includes(m[1])) return ["bad_edit", `只能改要确认的候选的核心机制：${e.pointer}`];
    const ess = d.essences.find((x) => x.candidate === m[1]);
    if (!ess || !editable(ess.masked, m[2].split("."))) return ["bad_edit", `没有这一栏，或不是文字栏：${m[2]}`];
    if (m[2] === "statement" && [...e.value].length > 80) return ["bad_edit", `${m[1]} 改完以后形状不对：一句话最多 80 字`];
  }
  return null;
}

/** 第 3 次确认：与 analysis_hub._check_g3 同口径。 */
function checkG3(d: AnalysisDetail, dec: AnDecision): [string, string] | null {
  const confirmed = d.placements.map((p) => p.candidate);
  const toImpl = dec.to_implementation ?? [];
  const hold = (dec.hold ?? []).map((r) => r.candidate), excl = (dec.exclude ?? []).map((r) => r.candidate);
  const back = (dec.back ?? []) as string[];
  const backC = back.filter((b) => b.startsWith("C")), toGate = back.filter((b) => !b.startsWith("C"));
  const named = [...toImpl, ...hold, ...excl, ...backC];
  const unknown = [...new Set(named)].filter((x) => !confirmed.includes(x)).sort();
  if (unknown.length) return ["unknown_candidate", `没有进到映射的候选 ${unknown.join(", ")}`];
  if (toGate.some((b) => b !== "闸点2")) return ["bad_back", "第 3 次确认只能整个退回到第 2 次确认"];
  if (toGate.length) return named.length || dec.library_import ? ["back_alone", "退回第 2 次确认时，这一次不再逐个定、也不存报告"] : null;
  const twice = [...new Set(named.filter((c, i) => named.indexOf(c) !== i))].sort();
  if (twice.length) return ["two_ways", `同一个候选只能有一种去向：${twice.join(", ")}`];
  const undecided = confirmed.filter((c) => !named.includes(c));
  if (undecided.length) return ["undecided", `还没有决定：${undecided.join(", ")}（交实现线、搁置、排除或重新映射）`];
  for (const c of toImpl) {
    const h = d.order?.held.find((x) => x.candidate === c);
    if (h) return ["held", `${c} 在挂起（${h.note ?? d.words.held[h.why] ?? h.why}），不能直接交实现线`];
  }
  return null;
}

export function analysesMock(now: () => number) {
  const doc = clone(RECORDED) as unknown as { list: AnalysesView; details: Record<string, AnalysisDetail>; artifacts: Record<string, Record<string, unknown>>; bang: BangView };

  const list = (): AnalysesView => ({
    ...doc.list,
    items: doc.list.items.map((it) => {
      const d = doc.details[it.run];
      return { ...it, waiting: d.waiting };
    }),
  });

  function decide(run: string, body: { block?: unknown; deliver_seq?: unknown; budget_add_usd_milli?: unknown }): Res {
    const d = doc.details[run];
    if (!d) return err(404, "unknown_ref", `没有这次分析：${run}`);
    if (typeof body.block !== "string" || typeof body.deliver_seq !== "number") return err(400, "schema_error", "请求体是 {block: 决定块原文, deliver_seq: 你看的那次交付, budget_add_usd_milli?}");
    const add = body.budget_add_usd_milli ?? 0;
    if (typeof add !== "number" || !Number.isInteger(add) || add < 0 || add > 100_000) return err(400, "schema_error", "budget_add_usd_milli 取 0 到 100000 的整数");
    const w = d.waiting;
    if (!w) return err(409, "not_at_gate", `这次分析现在不在等你确认（${d.step}）`);
    if ([...body.block.trim()].length > MAX_CHARS) return err(400, "schema_error", `决定块太长：最多 ${MAX_CHARS} 字`);
    if (body.deliver_seq !== w.deliver_seq) return err(409, "stale_view", "你看的不是最新一次交付，请刷新");
    if (w.submitted) return err(409, "already_submitted", "这一次确认已经提交过，等引擎续做");
    const parsed = parseBlock(body.block, w.gate);
    if ("error" in parsed) return err(400, parsed.error[0], parsed.error[1]);
    const dec = parsed.dec;
    if (w.gate !== "G1") {
      const bad = w.gate === "G2" ? checkG2(d, dec) : checkG3(d, dec);
      if (bad) return err(400, bad[0], bad[1]);
    } else {
      const ids = new Set((d.candidates_doc?.candidates ?? []).map((c) => c.id));
      const picked = dec.pick ?? [];
      const excluded = (dec.exclude ?? []).map((r) => r.candidate);
      const unknown = [...new Set([...picked, ...excluded])].filter((x) => !ids.has(x)).sort();
      if (unknown.length) return err(400, "unknown_candidate", `没有候选 ${unknown.join(", ")}`);
      if (!picked.length) return err(400, "nothing_picked", "请至少选一个候选");
      if (picked.some((x) => excluded.includes(x))) return err(400, "pick_and_exclude", "同一个候选不能既选又排除");
      for (const e of dec.edit ?? []) {
        const [cid, fld] = e.pointer.split(".");
        if (!ids.has(cid) || fld !== "title" || !e.value.trim()) return err(400, "bad_edit", `第 1 次确认只能改候选的标题：${e.pointer}`);
      }
    }
    const row: AnSubmitted = {
      run, gate: w.gate, deliver_seq: w.deliver_seq, block: body.block, block_sha256: "", decision: dec,
      budget_add_usd_milli: add, by: "human", at: new Date(now()).toISOString().replace(/\.\d+Z$/, "Z"), forwarded: false,
    };
    d.submitted = [row];
    d.history = [...d.history, row];
    d.waiting = { ...w, submitted: true };
    return { status: 200, body: { ok: true, submitted: row } };
  }

  /** 返回 null 表示不归这里管。 */
  return function route(method: string, path: string, authorized: () => Res | null, parse: () => unknown): Res | null {
    if (path === "/v1/fenjue/bang") return method === "GET" ? { status: 200, body: doc.bang } : err(405, "schema_error", "只读");
    if (path === "/v1/analyses") return method === "GET" ? { status: 200, body: list() } : err(405, "schema_error", "只读");
    const m = path.match(/^\/v1\/analyses\/([^/]+)(?:\/(decision)|\/artifacts\/([0-9a-f]{64}))?$/);
    if (!m) return path.startsWith("/v1/analyses/") ? err(404, "unknown_ref", `没有端点 ${path}`) : null;
    const run = decodeURIComponent(m[1]);
    const d = doc.details[run];
    if (m[2]) {
      if (method !== "POST") return err(405, "schema_error", "只收 POST");
      const no = authorized();
      if (no) return no;
      const b = parse();
      return decide(run, b && typeof b === "object" ? (b as Record<string, unknown>) : {});
    }
    if (method !== "GET") return err(405, "schema_error", "只读");
    if (!d) return err(404, "unknown_ref", `没有这次分析：${run}`);
    if (m[3]) {
      const a = d.artifacts.find((x) => x.sha256 === m[3]);
      if (!a) return err(404, "unknown_ref", "这次分析没有这份产物");
      return { status: 200, body: { name: a.name, sha256: a.sha256, kind: a.kind, content: doc.artifacts[run]?.[a.sha256] ?? null } };
    }
    return { status: 200, body: d };
  };
}
