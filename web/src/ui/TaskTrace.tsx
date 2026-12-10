// 任务页“结构 → 执行轨迹”：全链路追踪（任务详情 v6 §2.2）。原来是“过程”一栏；“过程”现在是工作记录（ui/TaskStory.tsx），逐条的完整记录在这里。把事件账（编排、授权、预算、交付、判定、人的操作）与每个会话的活动
// （思考、模型调用、自述、工具调用与输出）按时间合成一条轨迹，按会话与轮次分组；可筛、可搜、可只看一个会话、可跟到最新。
// 只排版两路数据里已有的字段（合并在 model/trace.ts，纯函数）；访问申请还没批时，就在请求发生的那一行给出处理入口。
// 一条一行（时刻、种类、一句话摘要，右侧是状态与用时），点开才有命令全文、输出、思考全文；出错、输出被截断、
// 模型输出到上限、人插手的地方在一行里就标出来。连续同类的调用并成一行带计数（规则在 model/groups.ts，与执行图共用）。
import { useEffect, useMemo, useRef, useState } from "react";
import { Brain, ChevronRight, Coins, CornerDownLeft, Cpu, FileText, Flag, KeyRound, Lightbulb, MessageSquare, PackageCheck, Play, RefreshCw, Scale, Scissors, Terminal, TriangleAlert, User, Wrench, type LucideIcon } from "lucide-react";
import type { Run } from "../model/groups";
import { group, headline, sigParts } from "../model/groups";
import { memoOf } from "../model/memo";
import { isSubTarget } from "../model/plan";
import type { ActFeed, Entry, Filter, SessionGroup, Trace } from "../model/trace";
import { buildTrace, byHuman, commandOf, dur, entryAtom, FILTER_WORD, FILTERS, FLAG_WORD, flagsOf, isExec, matches, STOP_WORD, tok } from "../model/trace";
import type { ActCall, ActEnd, ActThink, ActTurn } from "../api/activity-types";
import type { Event, LeaseRow } from "../api/types";
import { useServices } from "../app/context";
import { btnClass, Kbd } from "../kit";
import { usd } from "../model/text";
import type { ViewModel } from "../model/viewmodel";
import { Plain } from "./registers";
import { LEASE_WORD } from "./Sessions";
import { stepOf, useEvents } from "./TaskLog";
import { EvidenceDrawer } from "./TaskResult";

/** 在途会话的活动按游标轮询的间隔。 */
export const ACTIVITY_POLL_MS = 3000;
const NO_LEASES: LeaseRow[] = [];
const SKIP_KINDS = new Set(["judge", "rejudge"]); // 判定会话在判定箱里跑，没有 CLI 活动
const MAX_LEASES = 60;
const PREVIEW = 400;

type FeedState = ActFeed & { cursor: number; error: string | null; loaded: boolean };

/** 按游标轮询多个会话的活动：只轮询在途的会话，结束的取到底一次。回放（asOf）每个会话取一次，不轮询。 */
export function useActivities(leases: LeaseRow[], asOf: number | null): { feeds: Record<string, ActFeed>; errors: Record<string, string> } {
  const { api } = useServices();
  const store = useRef<{ asOf: number | null; m: Map<string, FeedState> }>({ asOf, m: new Map() });
  const [, bump] = useState(0);
  const want = leases.filter((l) => !SKIP_KINDS.has(l.kind)).slice(-MAX_LEASES);
  const key = `${asOf ?? "live"}|${want.map((l) => `${l.id}:${l.active ? 1 : 0}`).join(",")}`;
  useEffect(() => {
    if (store.current.asOf !== asOf) store.current = { asOf, m: new Map() };
    const m = store.current.m;
    let alive = true;
    const timers: ReturnType<typeof setTimeout>[] = [];
    const pull = async (l: LeaseRow) => {
      const cur = m.get(l.id) ?? { items: [], anchored: null, live: false, now: null, cursor: 0, error: null, loaded: false };
      try {
        const d = await api.activity(l.id, cur.cursor, asOf);
        if (!alive) return;
        const next: FeedState = { items: [...cur.items, ...d.items], anchored: d.anchored_through ?? null, live: asOf === null && (d.live || d.active), now: d.now?.id ?? null, cursor: d.next_after, error: null, loaded: true };
        m.set(l.id, next);
        bump((x) => x + 1);
        if (asOf === null && (d.live || d.active || l.active)) timers.push(setTimeout(() => void pull(l), ACTIVITY_POLL_MS));
      } catch (e) {
        if (!alive) return;
        m.set(l.id, { ...cur, error: (e as Error).message, loaded: true });
        bump((x) => x + 1);
        if (asOf === null && l.active) timers.push(setTimeout(() => void pull(l), ACTIVITY_POLL_MS * 2));
      }
    };
    for (const l of want) {
      const cur = m.get(l.id);
      if (!cur || !cur.loaded || l.active || cur.live) void pull(l);
    }
    return () => { alive = false; timers.forEach(clearTimeout); };
  }, [api, key]); // eslint-disable-line react-hooks/exhaustive-deps
  const feeds: Record<string, ActFeed> = {};
  const errors: Record<string, string> = {};
  for (const [id, f] of store.current.m) {
    if (f.items.length) feeds[id] = f;
    if (f.error) errors[id] = f.error;
  }
  return { feeds, errors };
}

export type TraceData = {
  trace: Trace | null; error: string | null; actErrors: Record<string, string>; t0: number;
  /** 本题到当前时刻的事件原样（进度板从里面挑计划项的历次更新）；还没读到为 null。 */
  events?: Event[] | null;
};

/** 任务页的轨迹：事件（到当前时刻）+ 各会话活动。 */
export function useTrace(pid: string, vm: ViewModel | null, asOf: number | null): TraceData {
  const { events, error } = useEvents(pid, vm?.seq ?? 0, vm !== null);
  const { feeds, errors } = useActivities(vm?.leases ?? NO_LEASES, asOf);
  const sig = Object.entries(feeds).map(([k, f]) => `${k}:${f.items.length}:${f.anchored}:${f.live}`).join(",");
  const trace = useMemo(() => (events ? buildTrace(events, feeds) : null), [events, sig]); // eslint-disable-line react-hooks/exhaustive-deps
  return { trace, error, actErrors: errors, t0: events?.[0]?.ts ?? 0, events };
}

const mmss = (ms: number) => { const s = Math.max(0, Math.floor(ms / 1000)); return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
export const kindWord = (k: string) => LEASE_WORD[k] ?? (k === "verify" ? "复核" : k === "recall" ? "回忆" : k);
/** 会话怎么称呼：子任务的求解（目标 sp_<seq>，体质修炼 011）叫“子任务”，其余按种类。 */
export const sessionWord = (k: string, target: string | null | undefined) => (k === "solve" && isSubTarget(target) ? "子任务" : kindWord(k));

/** 概要条（§2.1）：会话、模型调用、工具调用（失败）、token、花费；点数字跳到“过程”并套上筛选。 */
export function TraceSummary({ trace, spent, onPick }: { trace: Trace | null; spent: number; onPick: (f: Filter) => void }) {
  if (!trace) return null;
  const t = trace.totals;
  const item = (f: Filter, label: string, value: React.ReactNode, extra?: React.ReactNode) => (
    <button type="button" className="tr-sum-i" data-summary={f} onClick={() => onPick(f)}>
      <span className="t2">{label}</span><b className="k-mono">{value}</b>{extra}
    </button>
  );
  return (
    <div className="tr-sum" data-trace-summary aria-label="概要">
      {item("orch", "会话", t.sessions, t.live > 0 ? <span className="tr-live t2"><i aria-hidden="true" />{t.live} 个在途</span> : null)}
      {item("turn", "模型调用", t.turns)}
      {item("tool", "工具调用", t.calls, t.failed > 0 ? <span className="tr-bad t2">失败 {t.failed}</span> : null)}
      {item("turn", "token 入/出", `${tok(t.tokensIn)} / ${tok(t.tokensOut)}`)}
      <span className="tr-sum-i static"><span className="t2">花费</span><b className="k-mono" data-summary-spent>{usd(spent)}</b></span>
      {t.models.length > 0 && <span className="tr-sum-i static"><span className="t2">模型</span><b className="k-mono">{t.models.join("、")}</b></span>}
    </div>
  );
}

/** 一条的标题与短说明：执行图的节点与检视都用这一份。 */
export function labelOf(x: Entry): { label: string; sub: string } {
  switch (x.kind) {
    case "turn": { const t = x.item as ActTurn | undefined; return t ? { label: "模型调用", sub: `${tok(t.in)}→${tok(t.out)} · ${STOP_WORD[t.stop] ?? t.stop}` } : { label: "模型调用", sub: "" }; }
    case "cost": return { label: "模型调用", sub: `${tok(x.cost!.tokens_in)}→${tok(x.cost!.tokens_out)} · ${usd(x.cost!.usd_milli)}` };
    case "think": return { label: "思考", sub: (x.item as ActThink).redacted ? "已遮蔽" : (x.item as ActThink).text.slice(0, 18) };
    case "say": return { label: "自述", sub: x.text.slice(0, 18) };
    case "call": {
      if (x.item) { const c = x.item as ActCall; return { label: c.tool, sub: c.gist.slice(0, 22) }; }
      const exec = (x.ev?.body as { exec?: { command?: string } } | undefined)?.exec;
      return { label: x.tool ?? "工具", sub: (exec?.command ?? x.text).slice(0, 22) };
    }
    case "file": return { label: x.ev && memoOf(x.ev) ? "进度笔记" : "文件", sub: x.artifact ?? "" };
    case "carry": { const m = x.ev ? memoOf(x.ev) : null; return { label: "上下文接续", sub: m?.kind === "carry" && m.n !== null ? (m.n === 0 ? "接着之前的会话" : `第 ${m.n} 次`) : "" }; }
    case "session": return { label: x.ev?.kind === "lease" ? "会话开始" : "会话结束", sub: x.lease ?? "" };
    case "end": return { label: "一轮结束", sub: (x.item as ActEnd).ok ? "" : "异常" };
    default: {
      const s = x.ev ? stepOf(x.ev) : null;
      return { label: s?.k ?? x.kind, sub: x.text.replace(/^\S+\s/, "").slice(0, 20) };
    }
  }
}

const KIND_LABEL: Record<string, string> = { think: "思考", turn: "模型", cost: "模型", say: "自述", call: "工具", end: "轮末", file: "文件", carry: "接续" };
const KIND_ICON: Record<string, LucideIcon> = {
  think: Brain, turn: Cpu, cost: Cpu, say: MessageSquare, call: Wrench, end: CornerDownLeft, file: FileText, carry: RefreshCw,
  session: Play, plan: Lightbulb, human: User, scope: KeyRound, deliver: PackageCheck, judge: Scale, budget: Coins, alert: TriangleAlert,
};
const STATE_WORD: Record<string, string> = { now: "进行中", ok: "成功", bad: "出错", gone: "没等到结果" };

type Handlers = { onEvidence: (id: string) => void; onScope?: (requestId: string) => void; pendingScope: Set<string>; /** 回到“过程”工作记录里这一条所在的段落。 */ onStory?: (key: string) => void; /** 到“结构”的执行图上看这一条所在的节点。 */ onGraph?: (key: string) => void };

/** 一条的完整正文：命令全文与输出、思考全文、模型调用的各项用量。过程里点开一行、执行图的检视都用这一份。 */
export function EntryBody({ x, h }: { x: Entry; h: Handlers }) {
  switch (x.kind) {
    case "think": {
      const t = x.item as ActThink;
      if (t.redacted) return <span className="t2">上游遮蔽了这段思考，看不到内容。</span>;
      return <p className="tr-think-full" data-think-full><Plain text={t.text} /></p>;
    }
    case "turn": {
      const t = x.item as ActTurn;
      const cut = t.stop === "max_tokens" || t.stop === "refusal";
      return (
        <span className="tr-turn">
          <b className="k-mono">{t.model || "模型"}</b>
          <span className="k-mono t2">输入 {tok(t.in)} · 输出 {tok(t.out)}{t.cache_read ? ` · 缓存读 ${tok(t.cache_read)}` : ""}{t.cache_write ? ` · 缓存写 ${tok(t.cache_write)}` : ""}</span>
          <span className={`tk-tag${cut ? " need" : ""}`}>{STOP_WORD[t.stop] ?? (t.stop || "—")}</span>
          {x.cost ? <span className="k-mono">{usd(x.cost.usd_milli)}</span> : null}
        </span>
      );
    }
    case "cost": {
      const c = x.cost!;
      return <span className="tr-turn"><b className="k-mono">{c.model || "模型"}</b><span className="k-mono t2">输入 {tok(c.tokens_in)} · 输出 {tok(c.tokens_out)}{c.tokens_cached ? ` · 缓存 ${tok(c.tokens_cached)}` : ""}</span><span className="k-mono">{usd(c.usd_milli)}</span><span className="t2">端点代理的计量</span></span>;
    }
    case "say": return <span className="reg reg-narrative tr-say" data-register="narrative"><Plain text={x.text} /></span>;
    case "end": { const e = x.item as ActEnd; return <span className="t2">第 {e.round} 轮结束{e.ok ? "" : "（异常）"}{e.turns ? ` · CLI 记 ${e.turns} 轮` : ""}{e.ms ? ` · ${dur(e.ms)}` : ""}</span>; }
    case "call":
      if (x.item) {
        const c = x.item as ActCall;
        const r = x.result;
        const out = r?.gist ?? "";
        return (
          <span className="tr-call">
            <pre className="tr-cmd k-mono" data-call-command tabIndex={0}><Plain text={c.gist} /></pre>
            <span className="tr-call-h">
              <b className="k-mono">{c.tool}</b>
              <span className={`tr-st ${x.state}`}>{STATE_WORD[x.state ?? "gone"]}</span>
              {x.exit ? <span className="tk-tag need">退出码 {x.exit}</span> : null}
              {x.dur !== null && x.dur !== undefined && <span className="k-mono t2">{dur(x.dur)}</span>}
              {r?.size !== undefined && <span className="k-mono t2">{r.size} 字</span>}
              {x.truncated && <span className="tk-tag need">输出超过上限，被截断</span>}
              {x.anchored === false && <span className="tk-tag t2">未入账</span>}
              {x.artifact && <button type="button" className="chip tr-nowrap" data-action="trace-evidence" data-artifact-ref={x.artifact} onClick={() => h.onEvidence(x.artifact!)}>看执行记录<span className="k-mono ink3">{x.artifact}</span></button>}
            </span>
            {out && (
              <span className="tr-out" data-call-output>
                <span className="t2 tr-out-h">{r?.ok ? "输出" : "出错输出"}</span>
                <pre className="k-mono" tabIndex={0}><Plain text={out.length > PREVIEW ? `${out.slice(0, PREVIEW)}…` : out} /></pre>
                {(r?.size ?? 0) > out.length && <span className="t2">只显示开头{x.artifact ? "，完整输出在执行记录里" : ""}。</span>}
              </span>
            )}
          </span>
        );
      }
      break;
    default: break;
  }
  if (!x.ev) return null;
  const s = stepOf(x.ev);
  const req = x.ev.kind === "request_scope" ? `r_${x.ev.seq}` : null;
  return (
    <span className="tr-ev">
      {s?.body}
      {x.truncated && <span className="tk-tag need">输出超过上限，被截断</span>}
      {s?.art && <button type="button" className="tk-ref" data-ref={s.art} onClick={() => h.onEvidence(s.art!)}>{s.art}</button>}
      {req && h.pendingScope.has(req) && h.onScope && (
        <span className="tr-scope">
          <span className="tk-tag need">等你批</span>
          <button type="button" className={btnClass("ink", "sm")} onClick={() => h.onScope!(req)}>处理这条申请</button>
        </span>
      )}
    </span>
  );
}

function toneOf(x: Entry): string {
  if (x.state === "bad" || x.kind === "alert") return "bad";
  if (x.state === "now") return "live";
  if (x.kind === "think") return "think";
  if (x.kind === "turn" || x.kind === "cost") return "turn";
  if (x.ev) { const s = stepOf(x.ev); return s?.tone ?? ""; }
  return "";
}

/** 一行里的摘要：命令取首行，思考取首句，自述取首行；事件取它那一句说法。 */
function Brief({ x }: { x: Entry }) {
  switch (x.kind) {
    case "think": { const t = x.item as ActThink; return t.redacted ? <span className="t2">上游遮蔽了这段思考</span> : <Plain text={headline(t.text, true)} />; }
    case "say": return <Plain text={headline(x.text)} />;
    case "turn": {
      const t = x.item as ActTurn;
      const cut = t.stop === "max_tokens" || t.stop === "refusal";
      return <><b className="k-mono">{t.model || "模型"}</b><span className="k-mono t2">入 {tok(t.in)} · 出 {tok(t.out)}</span>{!cut && <span className="t2" data-stop={t.stop}>{STOP_WORD[t.stop] ?? (t.stop || "—")}</span>}</>;
    }
    case "cost": { const c = x.cost!; return <><b className="k-mono">{c.model || "模型"}</b><span className="k-mono t2">入 {tok(c.tokens_in)} · 出 {tok(c.tokens_out)}</span><span className="t2">端点代理的计量</span></>; }
    case "end": { const e = x.item as ActEnd; return <span className="t2">第 {e.round} 轮结束{e.turns ? ` · CLI 记 ${e.turns} 轮` : ""}</span>; }
    case "call":
      if (x.item) return <><b className="k-mono">{x.tool}</b><code className="tr-gist"><Plain text={headline(commandOf(x) ?? "")} /></code></>;
      break;
    default: break;
  }
  return x.ev ? <>{stepOf(x.ev)?.body}</> : null;
}

/** 一行右侧：醒目的标记（出错、被截断、到上限、等你批）、状态、用时或花费。 */
function Meta({ x, h }: { x: Entry; h: Handlers }) {
  const flags = flagsOf(x).filter((f) => f !== "human" && f !== "failed" && f !== "gone");
  const s = x.ev && !x.item ? stepOf(x.ev) : null;
  const req = x.ev?.kind === "request_scope" ? `r_${x.ev.seq}` : null;
  const turn = x.kind === "turn" ? (x.item as ActTurn) : null;
  return (
    <span className="tr-meta">
      {flags.map((f) => <span key={f} className="tr-flag" data-flag={f}>{f === "truncated" ? <Scissors aria-hidden="true" /> : <TriangleAlert aria-hidden="true" />}{FLAG_WORD[f]}</span>)}
      {turn && flags.length > 0 && <span className="sr-only" data-stop={turn.stop}>{STOP_WORD[turn.stop] ?? turn.stop}</span>}
      {x.exit ? <span className="tr-flag bad" data-flag="exit">退出码 {x.exit}</span> : null}
      {req && h.pendingScope.has(req) && h.onScope && (
        <span className="tr-scope" data-trace-scope={req}>
          <span className="tr-flag" data-flag="need">等你批</span>
          <button type="button" className={btnClass("ink", "sm")} data-action="trace-scope" onClick={(e) => { e.stopPropagation(); h.onScope!(req); }}>处理这条申请</button>
        </span>
      )}
      {x.anchored === false && <span className="tr-dim">未入账</span>}
      {x.kind === "call" && x.state && <span className={`tr-st ${x.state}`} data-call-state={x.state}>{STATE_WORD[x.state]}</span>}
      {x.kind === "call" && x.dur !== null && x.dur !== undefined && <span className="k-mono tr-dim">{dur(x.dur)}</span>}
      {x.kind === "end" && (x.item as ActEnd).ms ? <span className="k-mono tr-dim">{dur((x.item as ActEnd).ms)}</span> : null}
      {x.cost ? <span className="k-mono tr-dim" data-turn-cost>{usd(x.cost.usd_milli)}</span> : null}
      {s?.art && <button type="button" className="tk-ref" data-ref={s.art} onClick={(e) => { e.stopPropagation(); h.onEvidence(s.art!); }}>{s.art}</button>}
    </span>
  );
}

export function kindOf(x: Entry): { word: string; Icon: LucideIcon } {
  if (byHuman(x)) return { word: stepOf(x.ev!)?.k ?? "你", Icon: User };
  const s = x.ev && !x.item ? stepOf(x.ev) : null;
  if (x.kind === "call") return { word: s?.k ?? (isExec(x) ? "命令" : "工具"), Icon: isExec(x) ? Terminal : Wrench };
  return { word: s?.k ?? KIND_LABEL[x.kind] ?? x.kind, Icon: KIND_ICON[x.kind] ?? Flag };
}

type RowProps = { x: Entry; t0: number; h: Handlers; sel: boolean; open: boolean; onSel: () => void; onToggle: () => void };

/** 一条一行：时刻、种类、一句话摘要，右侧是标记、状态与用时；点开才有全文。 */
export function Row({ x, t0, h, sel, open, onSel, onToggle }: RowProps) {
  const { word, Icon } = kindOf(x);
  const flags = flagsOf(x);
  const hot = flags.some((f) => f === "truncated" || f === "cut" || f === "refused" || f === "abnormal");
  return (
    <li className={`tr-row ${toneOf(x)}${sel ? " sel" : ""}${flags.includes("human") ? " you" : ""}${hot ? " hot" : ""}${open ? " is-open" : ""}`}
      data-step={x.key} data-row={x.key} data-kind={x.kind} data-tool={x.tool} data-selected={sel} data-open={open} data-flags={flags.join(" ") || undefined}>
      <div className="tr-line" onClick={() => { onSel(); onToggle(); }}>
        <span className="tm k-mono">{mmss(x.at - t0)}</span>
        <span className="tr-kind"><Icon aria-hidden="true" /><span>{word}</span></span>
        <span className="tr-brief">{<Brief x={x} />}</span>
        <Meta x={x} h={h} />
        <button type="button" className="tr-chev" aria-expanded={open} aria-label={open ? "收起这一条" : "展开这一条"} data-action="row-toggle" onClick={(e) => { e.stopPropagation(); onSel(); onToggle(); }}><ChevronRight aria-hidden="true" /></button>
      </div>
      {open && <div className="tr-detail" data-row-detail><EntryBody x={x} h={h} />{h.onStory && <button type="button" className="k-link tr-to-story" data-action="trace-to-story" onClick={() => h.onStory!(x.key)}>在过程里看这一段</button>}{h.onGraph && <button type="button" className="k-link tr-to-story" data-action="trace-to-graph" onClick={() => h.onGraph!(x.key)}>在执行图上看这一步</button>}</div>}
    </li>
  );
}

/** 连续同类的一组（model/groups.ts）：一行带计数，点开才逐条看。 */
function RunRow({ run, rowKey, members, t0, sel, open, onToggle, children }: { run: Run<Entry>; rowKey: string; members: number; t0: number; sel: boolean; open: boolean; onToggle: () => void; children: React.ReactNode }) {
  const { tool, program } = sigParts(run.sig);
  const exec = isExec(run.calls[0]);
  const total = run.calls.reduce((a, c) => a + (c.dur ?? 0), 0);
  const timed = run.calls.some((c) => c.dur !== null && c.dur !== undefined);
  const cost = run.items.reduce((a, c) => a + (c.cost?.usd_milli ?? 0), 0);
  const gists = run.calls.slice(0, 8).map((c) => headline(commandOf(c) ?? "", false, 80));
  const Icon = exec ? Terminal : Wrench;
  return (
    <li className={`tr-row tr-run${sel ? " sel" : ""}${open ? " is-open" : ""}`} data-run={rowKey} data-row={rowKey} data-run-sig={run.sig} data-run-count={run.calls.length} data-selected={sel} data-open={open}>
      <div className="tr-line" onClick={onToggle}>
        <span className="tm k-mono">{mmss(run.items[0].at - t0)}</span>
        <span className="tr-kind"><Icon aria-hidden="true" /><span>{exec ? "命令" : "工具"}</span></span>
        <span className="tr-brief">
          <b className="k-mono">{program ?? tool}</b>
          <span className="tr-count" data-run-times>连续 {run.calls.length} 次</span>
          <span className="tr-gists k-mono t2"><Plain text={gists.join("  ·  ")} />{run.calls.length > gists.length ? " …" : ""}</span>
        </span>
        <span className="tr-meta">
          <span className="tr-st ok">都成功</span>
          {timed && <span className="k-mono tr-dim">{dur(total)}</span>}
          {cost > 0 && <span className="k-mono tr-dim">{usd(cost)}</span>}
        </span>
        <button type="button" className="tr-chev" aria-expanded={open} aria-label={open ? `收起这 ${run.calls.length} 次` : `逐条看这 ${run.calls.length} 次`} data-action="run-toggle" onClick={(e) => { e.stopPropagation(); onToggle(); }}><ChevronRight aria-hidden="true" /></button>
      </div>
      {open && <ol className="tr-list-in tr-run-in" data-run-members={members}>{children}</ol>}
    </li>
  );
}

function SessionHead({ g, t0 }: { g: SessionGroup; t0: number }) {
  return (
    <span className="tr-sess-h">
      <span className={`pulse${g.active ? "" : " off"}`} aria-hidden="true" />
      <b>{sessionWord(g.kind, g.target)}会话</b>
      <span className="k-mono ink3">{g.lease}</span>
      {g.model && <span className="k-mono t2">{g.model}</span>}
      <span className="t2 k-mono">{mmss(g.start - t0)}{g.end !== null ? `–${mmss(g.end - t0)}` : " 起"}</span>
      <span className="t2">{g.active ? "在做" : g.outcome ? `结束（${g.outcome}）` : "已结束"}</span>
      {g.after && <span className="t2">接力自 <span className="k-mono">{g.after}</span></span>}
      <span className="grow" />
      <span className="t2 k-mono">模型 {g.turns} · 工具 {g.calls}{g.failed ? ` · 失败 ${g.failed}` : ""}{g.tokens.in ? ` · ${tok(g.tokens.in)}/${tok(g.tokens.out)}` : ""}{g.usd_milli ? ` · ${usd(g.usd_milli)}` : ""}</span>
    </span>
  );
}

export function TaskTrace({ data, vm, seq, live, filter, onFilter, focus, onScope, onStory, onGraph }: {
  data: TraceData; vm: ViewModel; seq: number; live: boolean;
  filter: Filter; onFilter: (f: Filter) => void;
  /** 从执行图“在过程里定位”过来的条目。 */
  focus?: string | null;
  onScope?: (requestId: string) => void;
  /** 回到“过程”的工作记录。 */
  onStory?: (key: string) => void;
  onGraph?: (key: string) => void;
}) {
  const { trace, error, actErrors, t0 } = data;
  const [q, setQ] = useState("");
  const [lease, setLease] = useState<string | null>(null);
  const [detail, setDetail] = useState(true);
  // 展开状态：allOpen 是“全部展开/全部收起”定的底，flipped 记与底相反的那些行（条目的 key 或组的 key）
  const [allOpen, setAllOpen] = useState(false);
  const [flipped, setFlipped] = useState<Set<string>>(() => new Set());
  const [follow, setFollow] = useState(true);
  const [sel, setSel] = useState<string | null>(focus ?? null);
  const [ev, setEv] = useState<string | null>(null);
  const listRef = useRef<HTMLOListElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const pendingScope = useMemo(() => new Set(vm.todo.filter((t) => t.why === "scope_request").map((t) => t.target)), [vm.todo]);
  const h: Handlers = { onEvidence: setEv, onScope, pendingScope, onStory, onGraph };

  const brief = (x: Entry) => detail || !(x.kind === "think" || x.kind === "turn" || x.kind === "cost" || x.kind === "end");
  const shown = (x: Entry) => brief(x) && matches(x, filter, q.trim(), lease);
  const isOpen = (key: string) => allOpen !== flipped.has(key);
  const toggle = (key: string) => setFlipped((s) => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n; });
  const setAll = (v: boolean) => { setAllOpen(v); setFlipped(new Set()); };
  // 筛选或搜索时不合并：要找的那几条直接排出来
  const merging = filter === "all" && q.trim() === "";

  // 先把要排的行算出来（条目，或连续同类的一组），键盘上下与“跟随最新”都按这份走
  type VRow = { type: "entry"; x: Entry } | { type: "run"; key: string; run: Run<Entry>; members: Entry[]; open: boolean };
  const rowsOf = (ents: Entry[]): VRow[] => {
    if (!merging) return ents.filter(shown).map((x) => ({ type: "entry", x }));
    return group(ents, entryAtom).flatMap((u): VRow[] => {
      if (u.type === "step") return u.step.items.filter(shown).map((x) => ({ type: "entry", x }));
      const members = u.run.items.filter(shown);
      if (members.length === 0) return [];
      const key = `run:${u.run.calls[0].key}`;
      // 选中的条目在组里（从执行图定位过来、或键盘走进去）：这一组开着
      return [{ type: "run", key, run: u.run, members, open: isOpen(key) || members.some((x) => x.key === sel) }];
    });
  };
  const plan = (trace?.blocks ?? []).map((b) => (b.type === "entry"
    ? { b, rows: shown(b.entry) ? [{ type: "entry" as const, x: b.entry }] : [], rounds: [] }
    : { b, rows: [], rounds: b.group.rounds.map((r) => ({ r, rows: rowsOf(r.entries) })).filter((r) => r.rows.length > 0) }));
  const nav: string[] = [];
  const count = { rows: 0 };
  const walk = (rows: VRow[]) => { for (const r of rows) { count.rows++; if (r.type === "entry") nav.push(r.x.key); else { nav.push(r.key); if (r.open) for (const x of r.members) nav.push(x.key); } } };
  for (const p of plan) { walk(p.rows); for (const r of p.rounds) walk(r.rows); }
  const navKeys = nav.join(",");

  useEffect(() => { if (focus) { setSel(focus); setFollow(false); setFilterAll(); } }, [focus]); // eslint-disable-line react-hooks/exhaustive-deps
  const setFilterAll = () => { onFilter("all"); setQ(""); setLease(null); };
  // 选中的行滚到可见处；跟随最新时滚到最后一行
  useEffect(() => {
    const el = listRef.current;
    if (!el) return;
    const target = sel && !follow ? el.querySelector<HTMLElement>(`[data-row="${CSS.escape(sel)}"]`) : live && follow ? [...el.querySelectorAll<HTMLElement>("[data-row]")].at(-1) : null;
    target?.scrollIntoView?.({ block: "nearest" });
  }, [sel, follow, live, navKeys]);

  // 键盘：j/k 上下一行，Enter 展开或收起，/ 搜索，f 切跟随
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (e.metaKey || e.ctrlKey || e.altKey || (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)))) return;
      const i = sel === null ? -1 : nav.indexOf(sel);
      if (e.key === "j" || e.key === "k" || ((e.key === "ArrowDown" || e.key === "ArrowUp") && sel !== null && !(t && /^(BUTTON|A|SUMMARY|PRE)$/.test(t.tagName)))) {
        e.preventDefault();
        const n = e.key === "j" || e.key === "ArrowDown" ? Math.min(nav.length - 1, i + 1) : Math.max(0, i < 0 ? nav.length - 1 : i - 1);
        if (nav[n] !== undefined) { setSel(nav[n]); setFollow(false); }
      } else if (e.key === "Enter" && sel && i >= 0 && !(t && /^(BUTTON|A|SUMMARY)$/.test(t.tagName))) {
        e.preventDefault(); toggle(sel);
      } else if (e.key === "/") { e.preventDefault(); searchRef.current?.focus(); }
      else if (e.key === "f") { setFollow((v) => !v); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  if (!trace) return <p className="t2">{error ? <>读不到过程：<Plain text={error} /></> : "读取过程…"}</p>;
  const errs = Object.entries(actErrors);
  const pick = (key: string) => { setSel(key); setFollow(false); };
  const row = (x: Entry) => <Row key={x.key} x={x} t0={t0} h={h} sel={sel === x.key} open={isOpen(x.key)} onSel={() => pick(x.key)} onToggle={() => toggle(x.key)} />;
  const vrow = (r: VRow) => (r.type === "entry" ? row(r.x) : (
    <RunRow key={r.key} run={r.run} rowKey={r.key} members={r.members.length} t0={t0} sel={sel === r.key} open={r.open}
      onToggle={() => { pick(r.key); if (r.open && !isOpen(r.key)) return; toggle(r.key); }}>
      {r.members.map(row)}
    </RunRow>
  ));
  const anyOpen = allOpen || flipped.size > 0;

  return (
    <div className="tr" data-trace data-filter={filter} data-merging={merging}>
      <div className="tr-bar" role="toolbar" aria-label="筛选执行轨迹">
        <div className="tr-filters" role="group" aria-label="类型">
          {FILTERS.filter((f) => f === "all" || trace.counts[f] > 0).map((f) => (
            <button key={f} type="button" className="tr-chip" aria-pressed={filter === f} data-filter={f} onClick={() => onFilter(f)}>
              {FILTER_WORD[f]}<span className="k-mono">{trace.counts[f]}</span>
            </button>
          ))}
        </div>
        <div className="tr-tools">
          <label className="tr-search">
            <span className="sr-only">搜索命令、输出、自述、思考</span>
            <input ref={searchRef} type="search" placeholder="搜索命令、输出、自述、思考" value={q} data-trace-search onChange={(e) => setQ(e.target.value)} />
            <Kbd>/</Kbd>
          </label>
          {trace.sessions.length > 1 && (
            <select aria-label="只看一个会话" value={lease ?? ""} data-trace-lease onChange={(e) => setLease(e.target.value || null)}>
              <option value="">全部会话</option>
              {trace.sessions.map((g) => <option key={g.lease} value={g.lease}>{sessionWord(g.kind, g.target)} {g.lease}{g.active ? "（在做）" : ""}</option>)}
            </select>
          )}
          <div className="tr-seg" role="group" aria-label="详略">
            <button type="button" aria-pressed={!detail} data-action="trace-brief" onClick={() => setDetail(false)}>概要</button>
            <button type="button" aria-pressed={detail} data-action="trace-detail" onClick={() => setDetail(true)}>详细</button>
          </div>
          <div className="tr-seg" role="group" aria-label="展开与收起">
            <button type="button" data-action="trace-expand" disabled={allOpen && flipped.size === 0} onClick={() => setAll(true)}>全部展开</button>
            <button type="button" data-action="trace-collapse" disabled={!anyOpen} onClick={() => setAll(false)}>全部收起</button>
          </div>
          {live && (
            <button type="button" className={`tr-follow${follow ? " on" : ""}`} aria-pressed={follow} data-action="trace-follow" onClick={() => setFollow((v) => !v)}>
              <span className="tl-dot" aria-hidden="true" />跟随最新<Kbd>F</Kbd>
            </button>
          )}
        </div>
      </div>
      {errs.length > 0 && <p className="t2 tr-err" data-trace-act-error>有 {errs.length} 个会话的活动读不到（{errs.map(([k, v]) => `${k}：${v}`).join("；")}），下面只排了事件账里的那部分。</p>}
      {count.rows === 0 && <p className="t2" data-trace-empty>{trace.entries.length === 0 ? (live ? "正在起会话…" : "这一刻还没有活动。") : "没有符合筛选的条目。"}<button type="button" className="k-link" onClick={setFilterAll}>清除筛选</button></p>}
      <ol ref={listRef} className="tr-list" data-steps data-live={live}>
        {plan.map((p) => {
          if (p.b.type === "entry") return p.rows.map(vrow);
          const g = p.b.group;
          if (p.rounds.length === 0 && (filter !== "all" || q || (lease && lease !== g.lease))) return null;
          const many = g.rounds.length > 1;
          return (
            <li key={g.lease} className={`tr-sess${g.active ? " on" : ""}`} data-trace-session={g.lease} data-active={g.active}>
              <details open={g.active || trace.sessions.length <= 3 || !!q || filter !== "all" || g.entries.some((x) => x.key === sel) || p.rounds.some((r) => r.rows.some((v) => v.type === "run" && v.key === sel))}>
                <summary><SessionHead g={g} t0={t0} /></summary>
                <ol className="tr-rounds">
                  {p.rounds.map(({ r, rows }) => (many ? (
                    <li key={r.n} className="tr-round" data-trace-round={r.n}>
                      <div className="tr-round-h t2">{r.n === 0 ? "会话开始" : `第 ${r.n} 轮 · 模型调用 ${r.turns} · 工具调用 ${r.calls} · ${dur(r.to - r.from)}`}</div>
                      <ol className="tr-list-in">{rows.map(vrow)}</ol>
                    </li>
                  ) : <li key={r.n} className="tr-round solo"><ol className="tr-list-in">{rows.map(vrow)}</ol></li>))}
                </ol>
              </details>
            </li>
          );
        })}
      </ol>
      {trace.entries.length > 2000 && <p className="t2">条目超过 2000 条：完整的日志用命令行 <code>pd log</code> 看。</p>}
      <EvidenceDrawer id={ev} seq={seq} onClose={() => setEv(null)} />
    </div>
  );
}
