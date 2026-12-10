// 任务页“过程”：一篇工作记录。叙述（智能体的自述原文）是正文，动作是叙述下面灰色的一行汇总，点开才是动作清单，
// 再点一条才是命令全文与输出；思考与模型调用收在动作行尾部。人的操作单独成段、左侧蓝线，紧跟着的自述与它同段。
// 会话起止、交付、判定是章节标题，会话结束处给几条要点。段落怎么分、标记怎么数都在 model/story.ts（纯函数）；
// 这里不写任何数据里没有的话。完整的逐条记录在“结构 → 执行轨迹”（ui/TaskTrace.tsx）。
import { useEffect, useMemo, useRef, useState } from "react";
import { Brain, ChevronRight, CornerDownLeft, FileText, Flag, ListTree, NotebookPen, RefreshCw, Terminal, TriangleAlert, User, Wrench } from "lucide-react";
import type { ActEnd, ActThink, ActTurn } from "../api/activity-types";
import { headline, sigParts, unitsOf } from "../model/groups";
import { memoOf } from "../model/memo";
import { isSubTarget } from "../model/plan";
import type { Mark, Para, Point } from "../model/story";
import { paraMatches, progressOf, storyOf, sumWord, summarize, troubleOf } from "../model/story";
import type { Entry, SessionGroup } from "../model/trace";
import { commandOf, dur, isExec, STOP_WORD, tok } from "../model/trace";
import { btnClass, Kbd } from "../kit";
import { usd } from "../model/text";
import type { ViewModel } from "../model/viewmodel";
import { MemoBrief } from "./Memo";
import { Plain } from "./registers";
import { stepOf } from "./TaskLog";
import { EvidenceDrawer } from "./TaskResult";
import type { TraceData } from "./TaskTrace";
import { sessionWord } from "./TaskTrace";

const mmss = (ms: number) => { const s = Math.max(0, Math.floor(ms / 1000)); return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
const clock = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
const PREVIEW = 1200;
const STATE_WORD: Record<string, string> = { now: "进行中", bad: "出错", gone: "没等到结果" };

function markWord(m: Mark): string {
  if (m.kind === "fail-streak") return `${m.name ?? "同一"} 命令已连续失败 ${m.n} 次`;
  if (m.kind === "read-streak") return `已连续读了 ${m.n} 个文件`;
  return "没有说明";
}

type Ctx = {
  t0: number;
  onEvidence: (id: string) => void;
  onExec?: (key: string) => void;
  onScope?: (requestId: string) => void;
  pendingScope: Set<string>;
  rawOpen: Set<string>;
  toggleRaw: (key: string) => void;
  byKey: Map<string, Entry>;
};

/** 一次调用的原始面板：命令全文在上、输出在下，同一个面板；下面一行小字是退出码、字数、截断与两个入口。 */
function Raw({ x, c }: { x: Entry; c: Ctx }) {
  const cmd = commandOf(x) ?? "";
  const r = x.result;
  const out = r?.gist ?? "";
  return (
    <div className="st-raw" data-raw={x.key}>
      <div className="st-code">
        <pre className="k-mono" data-raw-command tabIndex={0}><Plain text={cmd} /></pre>
        {out && <pre className="k-mono st-out" data-raw-output tabIndex={0}><Plain text={out.length > PREVIEW ? `${out.slice(0, PREVIEW)}…` : out} /></pre>}
      </div>
      <p className="st-raw-f">
        {x.state && STATE_WORD[x.state] ? <span className={x.state === "now" ? "st-live" : "st-warn"}>{STATE_WORD[x.state]}</span> : null}
        {x.exit ? <span className="st-warn">退出码 {x.exit}</span> : null}
        {x.dur !== null && x.dur !== undefined && <span className="k-mono">{dur(x.dur)}</span>}
        {r?.size !== undefined && <span className="k-mono">{r.size} 字</span>}
        {x.truncated && <span className="st-warn">输出超过上限，被截断</span>}
        {(r?.size ?? 0) > out.length && out && <span>只显示开头{x.artifact ? "，完整输出在执行记录里" : ""}</span>}
        {x.anchored === false && <span>未入账</span>}
        {x.artifact && <button type="button" className="k-link" data-action="story-evidence" data-artifact-ref={x.artifact} onClick={() => c.onEvidence(x.artifact!)}>看执行记录 <span className="k-mono">{x.artifact}</span></button>}
        {c.onExec && <button type="button" className="k-link" data-action="story-to-exec" onClick={() => c.onExec!(x.key)}>在执行轨迹里看</button>}
      </p>
    </div>
  );
}

/** 动作清单里的一行：工具或命令的首行、退出码或结果状态、用时；点开是原始面板。 */
function ActRow({ x, c, hit }: { x: Entry; c: Ctx; hit: boolean }) {
  const open = c.rawOpen.has(x.key);
  const exec = isExec(x);
  const Icon = exec ? Terminal : Wrench;
  const bad = x.state === "bad" || x.state === "gone";
  return (
    <li className={`st-act${bad ? " bad" : ""}${hit ? " hit" : ""}`} data-act={x.key} data-call-state={x.state} data-open={open}>
      <button type="button" className="st-act-b" aria-expanded={open} data-action="act-toggle" onClick={() => c.toggleRaw(x.key)}>
        <Icon aria-hidden="true" />
        {!exec && <b className="k-mono">{x.tool}</b>}
        <code className="k-mono st-cmd"><Plain text={headline(commandOf(x) ?? "")} /></code>
        <span className="st-act-m">
          {x.exit ? <span className="st-warn" data-flag="exit">退出码 {x.exit}</span> : x.state && STATE_WORD[x.state] ? <span className={x.state === "now" ? "st-live" : "st-warn"} data-flag={x.state}>{STATE_WORD[x.state]}</span> : null}
          {x.truncated && <span className="st-warn" data-flag="truncated">被截断</span>}
          {x.dur !== null && x.dur !== undefined && <span className="k-mono">{dur(x.dur)}</span>}
        </span>
        <ChevronRight aria-hidden="true" className="st-chev" />
      </button>
      {open && <Raw x={x} c={c} />}
    </li>
  );
}

/** 这一条是不是进度笔记（会话登记的文件里单列出来的一种，焚决 24）。 */
const noteOf = (x: Entry) => { const m = x.ev ? memoOf(x.ev) : null; return m?.kind === "note" ? m : null; };
/** 一段里除进度笔记之外、跟着动作登记的文件数。 */
const filesOf = (p: Para) => p.extras.filter((x) => !noteOf(x)).length;

/** 一段的动作清单：连续同类按 #183 的规则并成一行带计数（搜索时不合并）。 */
function Acts({ p, c, merge, q, runOpen, toggleRun }: { p: Para; c: Ctx; merge: boolean; q: string; runOpen: Set<string>; toggleRun: (k: string) => void }) {
  const needle = q.trim().toLowerCase();
  const hit = (x: Entry) => needle !== "" && x.text.toLowerCase().includes(needle);
  const rows: React.ReactNode[] = [];
  const units = merge ? unitsOf(p.steps) : p.steps.map((step) => ({ type: "step" as const, step }));
  for (const u of units) {
    if (u.type === "step") { for (const x of u.step.calls) rows.push(<ActRow key={x.key} x={x} c={c} hit={hit(x)} />); continue; }
    const key = `run:${u.run.calls[0].key}`;
    const { tool, program } = sigParts(u.run.sig);
    const open = runOpen.has(key) || u.run.calls.some((x) => c.rawOpen.has(x.key));
    const total = u.run.calls.reduce((a, x) => a + (x.dur ?? 0), 0);
    rows.push(
      <li key={key} className="st-act st-run" data-run={key} data-run-count={u.run.calls.length} data-open={open}>
        <button type="button" className="st-act-b" aria-expanded={open} data-action="run-toggle" onClick={() => toggleRun(key)}>
          {isExec(u.run.calls[0]) ? <Terminal aria-hidden="true" /> : <Wrench aria-hidden="true" />}
          <b className="k-mono">{program ?? tool}</b>
          <span className="st-times">×{u.run.calls.length}</span>
          <code className="k-mono st-cmd"><Plain text={u.run.calls.slice(0, 6).map((x) => headline(commandOf(x) ?? "", false, 60)).join("  ·  ")} /></code>
          <span className="st-act-m">{u.run.calls.some((x) => x.dur !== null && x.dur !== undefined) && <span className="k-mono">{dur(total)}</span>}</span>
          <ChevronRight aria-hidden="true" className="st-chev" />
        </button>
        {open && <ol className="st-acts in">{u.run.calls.map((x) => <ActRow key={x.key} x={x} c={c} hit={hit(x)} />)}</ol>}
      </li>,
    );
  }
  for (const x of p.extras) {
    if (noteOf(x)) continue; // 进度笔记在动作行下面单列，一直看得到
    const s = x.ev ? stepOf(x.ev) : null;
    rows.push(
      <li key={x.key} className="st-act st-extra" data-extra={x.key}>
        <span className="st-act-b static"><FileText aria-hidden="true" /><span className="st-ev-body">{s?.body ?? "登记了一份文件"}</span>
          {x.artifact && <button type="button" className="k-link k-mono" data-ref={x.artifact} onClick={() => c.onEvidence(x.artifact!)}>{x.artifact}</button>}</span>
      </li>,
    );
  }
  return <ol className="st-acts" data-acts={p.key}>{rows}</ol>;
}

/** 思考与模型调用：收在动作行尾部的入口里，点开才看。 */
function Heads({ p }: { p: Para }) {
  return (
    <ul className="st-heads" data-heads={p.key}>
      {p.heads.map((x) => {
        if (x.kind === "think") {
          const t = x.item as ActThink;
          return <li key={x.key} className="st-think" data-think={x.key}><Brain aria-hidden="true" />{t.redacted ? <span>上游遮蔽了这段思考，看不到内容。</span> : <span><Plain text={t.text} /></span>}</li>;
        }
        if (x.kind === "turn") {
          const t = x.item as ActTurn;
          return <li key={x.key} className="st-turn k-mono" data-turn={x.key}>{t.model || "模型"} · 入 {tok(t.in)} · 出 {tok(t.out)}{t.cache_read ? ` · 缓存读 ${tok(t.cache_read)}` : ""} · {STOP_WORD[t.stop] ?? (t.stop || "—")}{x.cost ? ` · ${usd(x.cost.usd_milli)}` : ""}</li>;
        }
        const k = x.cost!;
        return <li key={x.key} className="st-turn k-mono" data-turn={x.key}>{k.model || "模型"} · 入 {tok(k.tokens_in)} · 出 {tok(k.tokens_out)} · {usd(k.usd_milli)} · 端点代理的计量</li>;
      })}
    </ul>
  );
}

function Points({ points, c, onPara }: { points: Point[]; c: Ctx; onPara: (k: string) => void }) {
  if (!points.length) return null;
  return (
    <ul className="st-points" data-points aria-label="要点">
      {points.map((pt, i) => {
        if (pt.kind === "did") return <li key={i} data-point="did"><span className="st-pt-k">做了</span><b>{pt.acts.map(sumWord).join("，")}</b></li>;
        if (pt.kind === "found") return <li key={i} data-point="found"><span className="st-pt-k">它说</span><button type="button" className="st-pt-b" data-point-para={pt.para} onClick={() => onPara(pt.para)}><b><Plain text={pt.text} /></b></button></li>;
        const s = pt.entry.ev ? stepOf(pt.entry.ev) : null;
        return <li key={i} data-point="delivered"><span className="st-pt-k">{pt.entry.kind === "judge" ? "判定" : "交付"}</span><b>{s?.body}</b>{s?.art && <button type="button" className="k-link k-mono" data-ref={s.art} onClick={() => c.onEvidence(s.art!)}>{s.art}</button>}</li>;
      })}
    </ul>
  );
}

export function TaskStory({ data, vm, seq, live, replay = false, focus, actions, onExec, onGraph, onScope }: {
  data: TraceData; vm: ViewModel; seq: number; live: boolean;
  /** 回放：时间轴拨到了过去的某一刻。 */
  replay?: boolean;
  /** 进度带右侧的操作（给出指导、停下并交付），由任务页给。 */
  actions?: React.ReactNode;
  /** 从别处定位过来的条目（或段落）的键；“lease:<会话>”是那个会话的章节。 */
  focus?: string | null;
  /** 跳到“结构 → 执行轨迹”；key 为空只是打开。 */
  onExec?: (key: string | null) => void;
  /** 跳到执行图上对应的段（执行图支持定位后由任务页传进来）。 */
  onGraph?: (key: string) => void;
  onScope?: (requestId: string) => void;
}) {
  const { trace, error, actErrors, t0 } = data;
  const story = useMemo(() => (trace ? storyOf(trace) : null), [trace]);
  const [q, setQ] = useState("");
  const [othersOpen, setOthersOpen] = useState(false);
  const [allOpen, setAllOpen] = useState(false);
  const [flipped, setFlipped] = useState<Set<string>>(() => new Set());
  const [rawOpen, setRawOpen] = useState<Set<string>>(() => new Set());
  const [runOpen, setRunOpen] = useState<Set<string>>(() => new Set());
  const [headsOpen, setHeadsOpen] = useState<Set<string>>(() => new Set());
  const [markOpen, setMarkOpen] = useState<Set<string>>(() => new Set());
  const [follow, setFollow] = useState(true);
  const [sel, setSel] = useState<string | null>(null);
  const [ev, setEv] = useState<string | null>(null);
  const listRef = useRef<HTMLOListElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const pendingScope = useMemo(() => new Set(vm.todo.filter((t) => t.why === "scope_request").map((t) => t.target)), [vm.todo]);
  const flip = (set: React.Dispatch<React.SetStateAction<Set<string>>>) => (k: string) => set((s) => { const n = new Set(s); if (n.has(k)) n.delete(k); else n.add(k); return n; });
  const toggle = flip(setFlipped), toggleRaw = flip(setRawOpen), toggleRun = flip(setRunOpen), toggleHeads = flip(setHeadsOpen), toggleMark = flip(setMarkOpen);
  const searching = q.trim() !== "";
  const paras = useMemo(() => story?.paras ?? [], [story]);
  const hits = useMemo(() => new Set(searching ? paras.filter((p) => paraMatches(p, q)).map((p) => p.key) : []), [paras, q, searching]);
  const nav = useMemo(() => paras.filter((p) => p.type !== "chapter").map((p) => p.key), [paras]);
  const navKeys = nav.join(",");
  const byKey = useMemo(() => new Map((trace?.entries ?? []).map((x) => [x.key, x])), [trace]);
  const groups = useMemo(() => new Map((trace?.sessions ?? []).map((g) => [g.lease, g])), [trace]);

  // 定位：键可以是条目的，也可以是段落的；那一段选中并展开，条目是调用的话原始面板也打开
  useEffect(() => {
    if (!focus || !story) return;
    // “lease:<会话>”：落到这个会话开始的那个章节（右栏会话上的入口；点的时候轨迹可能还没读完，所以在这里认）
    const lease = focus.startsWith("lease:") ? focus.slice(6) : null;
    const pk = lease !== null
      ? story.paras.find((p) => p.type === "chapter" && p.entry?.kind === "session" && p.entry.lease === lease)?.key ?? null
      : story.byEntry.get(focus) ?? (story.paras.some((p) => p.key === focus) ? focus : null);
    if (!pk) return;
    if (lease !== null) { setSel(pk); setFollow(false); setQ(""); return; }
    setSel(pk); setFollow(false); setQ("");
    if (pk !== focus) {
      setFlipped((s) => { const n = new Set(s); if (allOpen) n.delete(pk); else n.add(pk); return n; });
      if (byKey.get(focus)?.kind === "call") setRawOpen((s) => new Set(s).add(focus));
    }
  }, [focus, story === null]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const el = listRef.current;
    if (!el) return;
    const target = sel && !follow ? el.querySelector<HTMLElement>(`[data-para="${CSS.escape(sel)}"], [data-chapter="${CSS.escape(sel)}"]`) : live && follow ? [...el.querySelectorAll<HTMLElement>("[data-para]")].at(-1) : null;
    target?.scrollIntoView?.({ block: "nearest" });
  }, [sel, follow, live, navKeys]);

  const isOpen = (p: Para) => (p.calls.length + filesOf(p) > 0) && ((searching && hits.has(p.key)) || allOpen !== flipped.has(p.key));

  // 键盘：j / k 在段落间走，Enter 展开或收起动作清单，Esc 逐层收起（原始输出 → 动作清单 → 搜索），/ 搜索，f 切跟随
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      const typing = !!t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "Escape") {
        if (typing) { if (t === searchRef.current) { if (q) setQ(""); else searchRef.current?.blur(); e.stopPropagation(); } return; }
        const p = paras.find((x) => x.key === sel);
        const raws = p ? p.calls.filter((x) => rawOpen.has(x.key)).map((x) => x.key) : [];
        if (raws.length) { e.stopPropagation(); setRawOpen((s) => { const n = new Set(s); raws.forEach((k) => n.delete(k)); return n; }); }
        else if (p && isOpen(p) && !searching) { e.stopPropagation(); toggle(p.key); }
        else if (q) { e.stopPropagation(); setQ(""); }
        return;
      }
      if (typing) return;
      const i = sel === null ? -1 : nav.indexOf(sel);
      if (e.key === "j" || e.key === "k") {
        e.preventDefault();
        const n = e.key === "j" ? Math.min(nav.length - 1, i + 1) : Math.max(0, i < 0 ? nav.length - 1 : i - 1);
        if (nav[n] !== undefined) { setSel(nav[n]); setFollow(false); }
      } else if (e.key === "Enter" && sel && i >= 0 && !(t && /^(BUTTON|A|SUMMARY)$/.test(t.tagName))) {
        e.preventDefault(); toggle(sel);
      } else if (e.key === "/") { e.preventDefault(); searchRef.current?.focus(); }
      else if (e.key === "f") setFollow((v) => !v);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  });

  if (!trace || !story) return <p className="t2">{error ? <>读不到过程：<Plain text={error} /></> : "读取过程…"}</p>;
  const c: Ctx = { t0, onEvidence: setEv, onExec: onExec ? (k) => onExec(k) : undefined, onScope, pendingScope, rawOpen, toggleRaw, byKey };
  const prog = progressOf(trace, story);
  const errs = Object.entries(actErrors);
  const pick = (k: string) => { setSel(k); setFollow(false); };
  const setAll = (v: boolean) => { setAllOpen(v); setFlipped(new Set()); if (!v) { setRawOpen(new Set()); setRunOpen(new Set()); setHeadsOpen(new Set()); setMarkOpen(new Set()); } };
  const anyOpen = allOpen || flipped.size > 0 || rawOpen.size > 0;
  const stateWord = vm.closed ? "已结束" : prog.active ? "在做" : live ? "排队中" : "没有在途的会话";

  const chapter = (p: Para) => {
    const x = p.entry!;
    const g: SessionGroup | undefined = x.lease ? groups.get(x.lease) : undefined;
    const s = x.ev ? stepOf(x.ev) : null;
    let body: React.ReactNode = s?.body ?? null;
    let meta: React.ReactNode = null;
    if (x.kind === "session" && g) {
      if (x.ev?.kind === "lease") {
        body = <><b>{sessionWord(g.kind, g.target)}会话</b> <span className="k-mono">{g.lease}</span>{isSubTarget(g.target) && <span className="t2"> · 做 <span className="k-mono">{g.target}</span></span>}{g.after && <> · 接力自 <span className="k-mono">{g.after}</span></>}</>;
        meta = <>{g.model ? `${g.model} · ` : ""}模型 {g.turns} · 工具 {g.calls}{g.failed ? ` · 失败 ${g.failed}` : ""}{g.usd_milli ? ` · ${usd(g.usd_milli)}` : ""}</>;
      } else {
        body = <><b>{sessionWord(g.kind, g.target)}会话结束</b> <span className="k-mono">{g.lease}</span>{g.outcome ? `（${g.outcome}）` : ""}</>;
        meta = g.end !== null ? <>用时 {dur(g.end - g.start)}</> : null;
      }
    }
    return (
      <li key={p.key} className={`st-ch${x.kind === "deliver" ? " done" : ""}${g?.active && x.ev?.kind === "lease" ? " on" : ""}${sel === p.key ? " sel" : ""}`} data-chapter={p.key} data-chapter-kind={x.ev?.kind ?? x.kind} data-selected={sel === p.key || undefined}>
        <div className="st-ch-h">
          {g?.active && x.ev?.kind === "lease" && <span className="st-dot" aria-hidden="true" />}
          <span className="st-ch-t">{body}</span>
          {s?.art && x.kind !== "session" && <button type="button" className="k-link k-mono" data-ref={s.art} onClick={() => setEv(s.art!)}>{s.art}</button>}
          <span className="st-ch-m k-mono">{meta}{meta ? " · " : ""}{mmss(p.at - t0)}</span>
        </div>
        <Points points={p.points} c={c} onPara={pick} />
      </li>
    );
  };

  const eventLine = (p: Para) => {
    const x = p.entry!;
    const s = x.ev ? stepOf(x.ev) : null;
    const req = x.ev?.kind === "request_scope" ? `r_${x.ev.seq}` : null;
    const need = !!req && pendingScope.has(req);
    const warn = x.kind === "alert" || need || (x.kind === "end" && !(x.item as ActEnd).ok);
    const Icon = x.kind === "end" ? CornerDownLeft : warn ? TriangleAlert : x.kind === "carry" ? RefreshCw : Flag;
    return (
      <li key={p.key} className={`st-p st-ev${warn ? " warn" : ""}${sel === p.key ? " sel" : ""}${searching ? (hits.has(p.key) ? " hit" : " dim") : ""}`} data-para={p.key} data-para-type="event" data-kind={x.kind} data-selected={sel === p.key} onClick={() => pick(p.key)}>
        <div className="st-ev-l">
          <Icon aria-hidden="true" />
          <span className="st-ev-body">{x.kind === "end" ? <>第 {(x.item as ActEnd).round} 轮结束{(x.item as ActEnd).ok ? "" : "（异常）"}{(x.item as ActEnd).ms ? ` · ${dur((x.item as ActEnd).ms)}` : ""}</> : s?.body ?? x.text}</span>
          {need && onScope && <button type="button" className={btnClass("ink", "sm")} data-action="trace-scope" data-trace-scope={req!} onClick={(e) => { e.stopPropagation(); onScope(req!); }}>处理这条申请</button>}
          {s?.art && <button type="button" className="k-link k-mono" data-ref={s.art} onClick={(e) => { e.stopPropagation(); setEv(s.art!); }}>{s.art}</button>}
          <time className="st-tm k-mono">{mmss(p.at - t0)}</time>
        </div>
      </li>
    );
  };

  const work = (p: Para) => {
    const open = isOpen(p);
    const tr = troubleOf(p);
    const acts = summarize(p.calls);
    const hs = p.human?.ev ? stepOf(p.human.ev) : null;
    const notes = p.extras.flatMap((x) => { const m = noteOf(x); return m ? [{ x, m }] : []; });
    const files = p.extras.length - notes.length;
    const hasActs = p.calls.length + files > 0;
    const thinks = p.heads.filter((x) => x.kind === "think").length;
    const turns = p.heads.length - thinks;
    const headsShown = headsOpen.has(p.key);
    const markBtn = (m: Mark) => (
      <button key={m.kind + (m.name ?? "")} type="button" className={`st-mark${m.kind === "silent" ? " quiet" : ""}`} aria-expanded={markOpen.has(`${p.key}|${m.kind}|${m.name ?? ""}`)} data-mark={m.kind} data-mark-n={m.n}
        onClick={(e) => { e.stopPropagation(); toggleMark(`${p.key}|${m.kind}|${m.name ?? ""}`); }}>{markWord(m)}</button>
    );
    const amber = tr.failed.length + tr.gone.length + tr.truncated.length + tr.cut.length + tr.refused.length > 0;
    return (
      <li key={p.key} className={`st-p st-w${p.human ? " you" : ""}${sel === p.key ? " sel" : ""}${open ? " is-open" : ""}${searching ? (hits.has(p.key) ? " hit" : " dim") : ""}`}
        data-para={p.key} data-para-type="work" data-human={p.human ? p.human.ev?.kind : undefined} data-selected={sel === p.key} data-open={open} data-live={tr.now.length > 0 || undefined} onClick={() => pick(p.key)}>
        {p.human && (
          <div className="st-you" data-you={p.human.key}>
            <User aria-hidden="true" /><span className="st-you-k">{hs?.k ?? "你"}</span>
            <span className="st-you-body">{hs?.body ?? <Plain text={p.human.text} />}</span>
            <time className="st-tm k-mono">{mmss(p.human.at - t0)}</time>
          </div>
        )}
        {p.says.map((x, i) => (
          <p key={x.key} className="st-say" data-say={x.key}><Plain text={x.text} />{i === 0 && !p.human && <time className="st-tm k-mono">{mmss(x.at - t0)}</time>}</p>
        ))}
        {(hasActs || p.heads.length > 0 || amber) && (
          <div className="st-line" data-action-line={p.key}>
            {hasActs ? (
              <button type="button" className="st-sum" aria-expanded={open} data-action="para-toggle" onClick={(e) => { e.stopPropagation(); pick(p.key); toggle(p.key); }}>
                {tr.now.length > 0 ? <span className="st-dot" aria-hidden="true" /> : <ListTree aria-hidden="true" />}
                <span data-sum>{acts.map(sumWord).join(" · ") || `登记了 ${files} 份文件`}</span>
                {tr.now.length > 0 && <span className="st-live" data-flag="now">有 1 条在进行</span>}
              </button>
            ) : <span className="st-sum static"><Brain aria-hidden="true" /><span data-sum>{p.says.length === 0 && !p.human ? "没有动作，也没有说明" : "没有动作"}</span></span>}
            {p.marks.filter((m) => m.kind === "silent").map(markBtn)}
            {tr.failed.length > 0 && <span className="st-warn" data-flag="failed">其中 {tr.failed.length} 条失败</span>}
            {tr.gone.length > 0 && <span className="st-warn" data-flag="gone">{tr.gone.length} 条没等到结果</span>}
            {tr.truncated.length > 0 && <span className="st-warn" data-flag="truncated">{tr.truncated.length} 条输出被截断</span>}
            {tr.cut.length > 0 && <span className="st-warn" data-flag="cut">模型输出到上限</span>}
            {tr.refused.length > 0 && <span className="st-warn" data-flag="refused">模型拒绝回答</span>}
            {p.marks.filter((m) => m.kind !== "silent").map(markBtn)}
            <span className="st-line-r">
              {!p.human && p.says.length === 0 && <time className="st-tm k-mono">{mmss(p.at - t0)}</time>}
              {onGraph && p.calls.length > 0 && <button type="button" className="st-heads-b" data-action="story-to-graph" onClick={(e) => { e.stopPropagation(); onGraph(p.calls[0].key); }}>在执行图里看</button>}
              {p.heads.length > 0 && (
                <button type="button" className={`st-heads-b${thinks > 0 ? "" : " faint"}`} aria-expanded={headsShown} data-action="heads-toggle" onClick={(e) => { e.stopPropagation(); toggleHeads(p.key); }}>
                  {thinks > 0 ? `思考 ${thinks}` : ""}{thinks > 0 && turns > 0 ? " · " : ""}{turns > 0 ? `模型调用 ${turns}` : ""}
                </button>
              )}
            </span>
          </div>
        )}
        {p.marks.filter((m) => markOpen.has(`${p.key}|${m.kind}|${m.name ?? ""}`)).map((m) => (
          <ol key={m.kind + (m.name ?? "")} className="st-mark-l" data-mark-list={m.kind}>
            <li className="st-mark-h">数的是这 {m.keys.length} 条：</li>
            {m.keys.map((k) => { const x = byKey.get(k); return x ? (
              <li key={k}><button type="button" className="st-mark-i" data-mark-entry={k} onClick={(e) => { e.stopPropagation(); if (onExec) onExec(k); }}>
                <span className="k-mono">{mmss(x.at - t0)}</span><code className="k-mono st-cmd">{x.tool && !isExec(x) ? `${x.tool} ` : ""}<Plain text={headline(commandOf(x) ?? "", false, 120)} /></code>{x.exit ? <span className="st-warn">退出码 {x.exit}</span> : null}
              </button></li>) : null; })}
          </ol>
        ))}
        {notes.length > 0 && (
          <ul className="st-notes" data-notes={p.key}>
            {notes.map(({ x, m }) => (
              <li key={x.key} className="st-note" data-note={x.key}>
                <NotebookPen aria-hidden="true" />
                <span className="st-ev-body">进度笔记<MemoBrief m={m} /></span>
                <button type="button" className="k-link k-mono" data-ref={m.id} onClick={(e) => { e.stopPropagation(); setEv(m.id); }}>{m.id}</button>
              </li>
            ))}
          </ul>
        )}
        {headsShown && <Heads p={p} />}
        {open && <Acts p={p} c={c} merge={!searching} q={q} runOpen={runOpen} toggleRun={toggleRun} />}
      </li>
    );
  };

  return (
    <div className="st" data-story data-searching={searching}>
      <div className="st-band" data-story-band role="status" aria-label="进度">
        <div className="st-band-1">
        <span className={`st-dot${prog.active && live ? "" : " off"}`} aria-hidden="true" />
        <b className="st-band-s" data-band-state>{prog.kind ? `${sessionWord(prog.kind, prog.target)}会话` : "任务"}{stateWord}</b>
        {prog.round !== null && <span className="st-band-r" data-band-round>第 {prog.round} 轮</span>}
        <span className="st-band-n k-mono">
          <span data-band-elapsed title="用时">{clock(vm.budget.wallSpent)}</span>
          <span data-band-spent title="花费">{usd(vm.budget.spent)}</span>
          <span data-band-counts>模型 {trace.totals.turns} · 工具 {trace.totals.calls}</span>
        </span>
        </div>
        <div className="st-band-2">
        {prog.doing
          ? <button type="button" className="st-band-d" data-band-doing title={prog.doing} onClick={() => { if (prog.doingPara) pick(prog.doingPara); }}><Plain text={prog.doing} /></button>
          : <span className="st-band-d static" data-band-doing>{prog.now ? <Plain text={prog.now} /> : prog.lease ? "还没有自述" : "还没有会话"}</span>}
        {prog.ledger && (
          <span className="st-band-l" data-band-ledger title={replay ? "回放的是这一刻已入账的活动，与当时实时看到的逐字一致。" : "活动分段登记进事件账：入账后可在时间轴上回放，改动一个字都会被校验出来。"}>
            {replay ? `已入账 ${prog.ledger.done} 条` : prog.ledger.done === prog.ledger.total ? "已全部入账" : `已入账 ${prog.ledger.done} / ${prog.ledger.total} 条`}
          </span>
        )}
        {prog.others.length > 0 && (
          <button type="button" className="st-band-o" aria-expanded={othersOpen} data-action="band-others" onClick={() => setOthersOpen((v) => !v)}>+{prog.others.length} 个会话</button>
        )}
        {onExec && <button type="button" className="k-link st-band-x" data-action="story-open-exec" onClick={() => onExec(null)}>看执行记录</button>}
        {actions && <span className="st-band-a" data-band-actions>{actions}</span>}
        </div>
        {othersOpen && prog.others.length > 0 && (
          <ul className="st-band-ol" data-band-others>
            {prog.others.map((o) => (
              <li key={o.lease}>
                <button type="button" className="st-band-oi" data-band-other={o.lease} disabled={!o.key || !story.byEntry.has(o.key)}
                  onClick={() => { const k = o.key ? story.byEntry.get(o.key) : undefined; if (k) { pick(k); setOthersOpen(false); } }}>
                  <span className="st-dot" aria-hidden="true" />{sessionWord(o.kind, o.target)}会话 <span className="k-mono">{o.lease}</span><span className="st-band-ot">在做</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="st-tools" role="toolbar" aria-label="工作记录的工具">
        <label className="tr-search">
          <span className="sr-only">搜索自述与命令</span>
          <input ref={searchRef} type="search" placeholder="搜索自述与命令" value={q} data-story-search onChange={(e) => setQ(e.target.value)} />
          <Kbd>/</Kbd>
        </label>
        {searching && <span className="t2" data-story-hits>{hits.size} 段命中</span>}
        <span className="grow" />
        <div className="tr-seg" role="group" aria-label="展开与收起">
          <button type="button" data-action="story-expand" disabled={allOpen && flipped.size === 0} onClick={() => setAll(true)}>全部展开</button>
          <button type="button" data-action="story-collapse" disabled={!anyOpen} onClick={() => setAll(false)}>全部收起</button>
        </div>
        {live && (
          <button type="button" className={`tr-follow${follow ? " on" : ""}`} aria-pressed={follow} data-action="story-follow" onClick={() => setFollow((v) => !v)}>
            <span className="tl-dot" aria-hidden="true" />跟随最新<Kbd>F</Kbd>
          </button>
        )}
      </div>
      {errs.length > 0 && <p className="t2 tr-err" data-trace-act-error>有 {errs.length} 个会话的活动读不到（{errs.map(([k, v]) => `${k}：${v}`).join("；")}），下面只排了事件账里的那部分。</p>}
      {paras.length === 0 && <p className="t2" data-story-empty>{live ? "正在起会话…" : "这一刻还没有活动。"}</p>}
      {searching && hits.size === 0 && paras.length > 0 && <p className="t2" data-story-empty>没有命中的段落。<button type="button" className="k-link" onClick={() => setQ("")}>清除搜索</button></p>}
      <ol ref={listRef} className="st-list" data-steps data-live={live}>
        {paras.map((p) => (p.type === "chapter" ? chapter(p) : p.type === "event" ? eventLine(p) : work(p)))}
      </ol>
      <EvidenceDrawer id={ev} seq={seq} onClose={() => setEv(null)} />
    </div>
  );
}
