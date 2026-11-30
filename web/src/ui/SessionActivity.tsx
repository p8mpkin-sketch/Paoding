// 会话活动（开放道进度可见性；open-lane §3.1“创建后能看到智能体在做什么”）。
// 开放道的图台按设计是空的，进度在会话里：这里排版 GET /v1/leases/{id}/activity 的条目——
// 正在做的工具调用、最近一段自述、工具调用序列、耗时与花费。在途时每几秒按游标取增量。
// 只排版服务端给的字段：耗时取服务端的 elapsed_s，花费优先取 /budget 的按会话一行（与右栏同一口径）。
// 可回放的实时性（焚决首炼，炼档 001）：开放道的活动分段登记进事件账。还没入账的条目标“未入账”；
// exec 那一行可点开那次执行的留档（证据语域），自述不可点；回放（as_of）时只排那一刻已入账的条目，与当时实时所见相同。
import { useEffect, useRef, useState } from "react";
import { ChevronRight } from "lucide-react";
import type { ActCall, ActItem, ActResult, SessionActivity as Doc } from "../api/activity-types";
import { useServices } from "../app/context";
import { btnClass } from "../kit";
import type { Atom } from "../model/groups";
import { group, headline, sigOf, sigParts } from "../model/groups";
import { usd } from "../model/text";
import { Plain } from "./registers";
import { LEASE_WORD } from "./Sessions";
import { EvidenceDrawer } from "./TaskResult";

export const ACTIVITY_POLL_MS = 3000;
const SHOWN = 12; // 默认只排最近这么多条；其余点开

const mmss = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;

type State = { lease: string; doc: Doc | null; items: ActItem[]; error: string | null };

/** 按游标轮询一个会话的活动。会话不在途（服务端 live=false 且租约已结束）时停在最后一次。回放（asOf）只取一次。 */
export function useActivity(lease: string | null, poll: boolean, asOf: number | null = null): State {
  const { api } = useServices();
  const [st, setSt] = useState<State>({ lease: lease ?? "", doc: null, items: [], error: null });
  const cursor = useRef(0);
  useEffect(() => {
    cursor.current = 0;
    setSt({ lease: lease ?? "", doc: null, items: [], error: null });
    if (!lease) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try {
        const d = await api.activity(lease, cursor.current, asOf);
        if (!alive) return;
        cursor.current = d.next_after;
        setSt((s) => ({ lease, doc: d, items: [...(s.lease === lease ? s.items : []), ...d.items], error: null }));
        if (poll && asOf === null && (d.live || d.active)) timer = setTimeout(tick, ACTIVITY_POLL_MS);
      } catch (e) {
        if (!alive) return;
        setSt((s) => ({ ...s, error: (e as Error).message }));
        if (poll && asOf === null) timer = setTimeout(tick, ACTIVITY_POLL_MS * 2);
      }
    };
    void tick();
    return () => { alive = false; if (timer) clearTimeout(timer); };
  }, [api, lease, poll, asOf]);
  return st;
}

function statusWord(d: Doc): string {
  if (d.as_of !== undefined) return d.status === "none" ? "这一刻还没有入账的活动" : `回放到 seq=${d.as_of}`;
  if (d.status === "none") return d.active ? "正在起会话" : "没有留下活动";
  if (d.live) return d.closing ? "收尾中" : d.status === "collecting" ? "在收尾登记" : "在做";
  return d.status === "released" ? "已结束" : `已结束（${d.status}）`;
}

function CallRow({ c, r, now, pending, onEvidence }: { c: ActCall; r: ActResult | undefined; now: boolean; pending: boolean; onEvidence: (id: string) => void }) {
  const state = r ? (r.ok ? "ok" : "bad") : now ? "now" : "gone";
  const [open, setOpen] = useState(false);
  const first = headline(c.gist);
  const more = first !== c.gist.trim() || !!r?.gist;
  return (
    <li className={`act-call ${state}${open ? " is-open" : ""}`} data-act="call" data-tool={c.tool} data-state={state} data-anchored={pending ? "no" : "yes"}>
      <div className="act-line">
        <span className="act-mark" aria-hidden="true">{state === "ok" ? "✓" : state === "bad" ? "✗" : state === "now" ? "…" : "·"}</span>
        <b className="k-mono act-tool">{c.tool}</b>
        <code className="act-gist"><Plain text={first} /></code>
        {state === "bad" && <span className="act-flag">出错</span>}
        {pending && <span className="tk-tag t2" data-act-pending>未入账</span>}
        {r?.artifact && (
          <button type="button" className="chip" data-action="act-evidence" data-artifact-ref={r.artifact} onClick={() => onEvidence(r.artifact!)}>看执行记录<span className="k-mono ink3">{r.artifact}</span></button>
        )}
        {more ? <button type="button" className="act-chev" aria-expanded={open} aria-label={open ? "收起这一条" : "展开这一条"} data-action="act-toggle" onClick={() => setOpen((v) => !v)}><ChevronRight aria-hidden="true" /></button> : <span className="act-chev" aria-hidden="true" />}
      </div>
      {open && (
        <div className="act-out" data-act-out>
          {first !== c.gist.trim() && <pre className="k-mono" tabIndex={0}><Plain text={c.gist} /></pre>}
          {r?.gist ? <><span className="t2">{r.ok ? "结果" : "出错"}</span><pre className="k-mono" tabIndex={0}><Plain text={r.gist} /></pre></> : null}
        </div>
      )}
    </li>
  );
}

/** 条目序列：工具调用与它的结果合成一行；自述单列一行；一轮结束是一条分隔。
 *  连续同类的调用并成一行带计数（规则在 model/groups.ts，与过程列表、执行图是同一套）。 */
function Items({ items, now, anchored, onEvidence }: { items: ActItem[]; now: ActCall | null; anchored: number | null; onEvidence: (id: string) => void }) {
  const [all, setAll] = useState(false);
  const [openRuns, setOpenRuns] = useState<Set<number>>(() => new Set());
  const results = new Map(items.filter((x): x is ActResult => x.kind === "result").map((x) => [x.id, x]));
  const pending = (x: ActItem) => { const r = x.kind === "call" ? results.get(x.id) : undefined; return anchored !== null && Math.max(x.n, r?.n ?? 0) > anchored; };
  const atom = (x: ActItem): Atom => (
    x.kind === "turn" ? { role: "head", plain: x.stop !== "max_tokens" && x.stop !== "refusal" }
      : x.kind === "think" ? { role: "head", plain: true }
        : x.kind === "say" ? { role: "say", plain: true }
          : x.kind === "call" ? { role: "call", sig: sigOf(x.tool, x.tool === "exec" ? x.gist : null), plain: results.get(x.id)?.ok === true }
            : { role: "loose", plain: true });
  const seen = (x: ActItem) => x.kind === "call" || x.kind === "say" || x.kind === "end";
  type VRow = { type: "item"; x: ActItem } | { type: "run"; sig: string; calls: ActCall[] };
  const rows = group(items.filter((x) => x.kind !== "result"), atom).flatMap((u): VRow[] => (
    u.type === "run" ? [{ type: "run", sig: u.run.sig, calls: u.run.calls as ActCall[] }] : u.step.items.filter(seen).map((x) => ({ type: "item", x }))));
  const shown = all ? rows : rows.slice(-SHOWN);
  const one = (x: ActItem) => (
    x.kind === "call" ? <CallRow key={x.n} c={x} r={results.get(x.id)} now={now?.id === x.id} pending={pending(x)} onEvidence={onEvidence} />
      : x.kind === "say" ? <li key={x.n} className="act-say" data-act="say" data-anchored={pending(x) ? "no" : "yes"}><Plain text={x.text} />{pending(x) && <span className="tk-tag t2" data-act-pending>未入账</span>}</li>
        : x.kind === "end" ? <li key={x.n} className="act-end t2" data-act="end">第 {x.round} 轮结束{x.ok ? "" : "（异常）"}</li>
          : null);
  return (
    <>
      {rows.length > shown.length && (
        <button type="button" className={btnClass("bare", "sm")} data-action="activity-all" onClick={() => setAll(true)}>前面还有 {rows.length - shown.length} 条，展开全部</button>
      )}
      <ol className="act-list" data-act-list>
        {shown.map((v) => {
          if (v.type === "item") return one(v.x);
          const key = v.calls[0].n;
          const open = openRuns.has(key);
          const { tool, program } = sigParts(v.sig);
          return (
            <li key={`run${key}`} className={`act-run${open ? " is-open" : ""}`} data-act="run" data-run-count={v.calls.length}>
              <div className="act-line">
                <span className="act-mark ok" aria-hidden="true">✓</span>
                <b className="k-mono act-tool">{program ?? tool}</b>
                <span className="act-count">连续 {v.calls.length} 次</span>
                <code className="act-gist t2"><Plain text={v.calls.slice(0, 6).map((c) => headline(c.gist, false, 60)).join("  ·  ")} /></code>
                {v.calls.some(pending) && <span className="tk-tag t2">未入账</span>}
                <button type="button" className="act-chev" aria-expanded={open} aria-label={open ? `收起这 ${v.calls.length} 次` : `逐条看这 ${v.calls.length} 次`} data-action="act-run-toggle"
                  onClick={() => setOpenRuns((s) => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n; })}><ChevronRight aria-hidden="true" /></button>
              </div>
              {open && <ol className="act-list act-run-in">{v.calls.map(one)}</ol>}
            </li>
          );
        })}
      </ol>
    </>
  );
}

/** 一块面板。spent 由调用方给（/budget 的按会话花费）；没有就用活动端点里端点代理的账。
 *  asOf 给出时是回放：只排那一刻已入账的条目；seq 是证据抽屉读留档用的时刻（回放时即 asOf）。 */
export function SessionActivity({ lease, kind, spent, onClose, asOf = null, seq }: { lease: string; kind: string; spent?: number; onClose?: () => void; asOf?: number | null; seq: number }) {
  const { doc, items, error } = useActivity(lease, true, asOf);
  const [ev, setEv] = useState<string | null>(null);
  const live = !!doc && asOf === null && (doc.live || doc.active);
  const anchored = doc?.anchored_through ?? null;
  return (
    <section className="tk-act" aria-label="会话活动" data-activity data-lease={lease} data-live={live} data-replay={asOf !== null} data-ledger={anchored !== null}>
      <header className="act-head">
        <h2 className="ws-h">会话活动</h2>
        <span className={`pulse${live ? "" : " off"}`} aria-hidden="true" />
        <b>{LEASE_WORD[kind] ?? kind}</b>
        <span className="k-mono ink3">{lease}</span>
        {doc && <span className="t2" data-act-status>{statusWord(doc)}</span>}
        <span className="grow" />
        {doc && (
          <span className="act-nums k-mono t2">
            <span data-act-elapsed>{mmss(doc.elapsed_s)}</span>
            <span data-act-spent>{usd(spent ?? doc.spent_usd_milli)}</span>
            <span>工具调用 {doc.calls} 次</span>
            {doc.rounds > 1 && <span>第 {doc.rounds} 轮</span>}
          </span>
        )}
        {onClose && <button type="button" className={btnClass("bare", "sm")} data-action="activity-close" onClick={onClose}>收起</button>}
      </header>
      {error && <p className="error t2">读不到会话活动：<Plain text={error} /></p>}
      {!doc && !error && <p className="t2">读取中…</p>}
      {doc && (
        <>
          <div className="act-now" data-act-now>
            <span className="t2">正在做</span>
            {doc.now ? <span><b className="k-mono">{doc.now.tool}</b> <code><Plain text={doc.now.gist} /></code></span>
              : <span className="t2">{live ? (doc.status === "none" ? "会话正在起来" : "在想下一步") : "没有在做的事"}</span>}
          </div>
          {doc.last_say && (
            <blockquote className="reg reg-narrative act-said" data-register="narrative" data-act-said>
              <span className="reg-label">最近自述</span>
              <Plain text={doc.last_say.text} />
            </blockquote>
          )}
          {items.length > 0 ? <Items items={items} now={doc.now} anchored={live ? anchored : null} onEvidence={setEv} /> : <p className="t2">{asOf !== null ? "这一刻还没有入账的活动。" : "还没有工具调用。"}</p>}
          {anchored !== null && (
            <p className="t2 act-ledger" data-act-ledger>{asOf !== null ? "回放的是这一刻已入账的活动，与当时实时看到的逐字一致。" : live ? `已入账 ${anchored} / ${doc.total} 条：入账后可在时间轴上回放，改动一个字都会被校验出来。` : "活动已全部入账，可在时间轴上回放。"}</p>
          )}
        </>
      )}
      <EvidenceDrawer id={ev} seq={asOf ?? seq} onClose={() => setEv(null)} />
    </section>
  );
}
