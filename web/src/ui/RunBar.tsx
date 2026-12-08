// 任务页顶部状态条（执行模型重做 17 §3.1、§9.1、§9.4）：做到做完为止的任务此刻处在七种状态里的哪一种、
// 外加“有申请等你批”。它是任务页上唯一回答“现在有没有人在做”的地方：状态只取内核派生的 run，不由前端推断。
// 人能做的事就在条上：停下、指导、立即重试、回答求助、继续、追加预算继续、追问、采纳、关闭；等人批的访问申请
// 在条上展开现有的扩权卡逐个批。
// 两块：上面一行是状态与按钮（窄屏吸顶），下面是这个状态的细节与表单（随页面滚走）。两块同一个标题。
import { forwardRef, useEffect, useRef, useState } from "react";
import { CircleAlert, CircleCheck, CirclePause, Clock, Gauge, LoaderCircle, MessageCircleQuestion, MessageSquare, Play, RotateCw, ShieldAlert } from "lucide-react";
import type { SessionActivity } from "../api/activity-types";
import { ApiError } from "../api/client";
import { ops } from "../api/ops";
import type { RetryView } from "../api/run-types";
import type { PlanItem, RunState } from "../api/types";
import { useServices } from "../app/context";
import { btnClass } from "../kit";
import { doingItems, runningSpawns } from "../model/plan";
import { clockLine, retryLine, runLine, type RunAction, type RunKey } from "../model/run";
import { usd } from "../model/text";
import type { ViewModel } from "../model/viewmodel";
import { AskCard } from "./AskCard";
import { AGENT_POLL_MS, SUMMARY_ONLY } from "./live";
import { Plain } from "./registers";
import { ScopeCard } from "./ScopeCard";
import { CloseButton, FeedbackButtons, HaltButton } from "./TaskActions";
import { rejectText, useProposal } from "./useProposal";

/** 立即重试的回话停留多久。 */
export const MSG_MS = 6000;

const ICON: Record<RunKey, typeof Clock> = {
  working: LoaderCircle, scheduling: Clock, retrying: RotateCw, asked: MessageCircleQuestion,
  halted: CirclePause, exhausted: Gauge, delivered: CircleCheck, unknown: CircleAlert,
};

type Props = {
  pid: string;
  vm: ViewModel;
  /** 链头：继续（follow_up）要带上所见的链头。 */
  head: number;
  writable: boolean;
  /** 回放的序号；实时为 null。回放时显示那时的状态，按钮全部不可用，不读运行时的东西（退避、会话活动）。 */
  asOf: number | null;
  /** 连接断开时的一句话（“停在 seq N”）；连着为 null。 */
  stale: string | null;
  onHint: () => void;
  /** 交付之后的“追问”：落到底部的输入条。 */
  onFollow?: () => void;
  /** 交付之后的“看结果”。 */
  onResult?: () => void;
};

export function RunBar({ pid, vm, head, writable, asOf, stale, onHint, onFollow, onResult }: Props) {
  const run = vm.run;
  const busy = vm.leases.some((l) => l.active && l.kind === "solve");
  const line = runLine(run, busy);
  const Icon = ICON[line.key];
  const answerRef = useRef<HTMLTextAreaElement>(null);
  const resumeRef = useRef<HTMLInputElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const live = asOf === null;
  const askOf = (id: string | undefined) => (id ? vm.asks.find((a) => a.id === id) ?? null : null);
  const primaryAsk = run?.state === "asked" ? askOf(run.ask) : null;
  // 还没答的求助：服务端 /work 给的 asked 项就是它们（这一轮的）；停下等的那一条在上面单列
  const openAsks = vm.todo.filter((t) => t.why === "asked").map((t) => askOf(t.target)).filter((a): a is NonNullable<typeof a> => a !== null && a.id !== primaryAsk?.id);
  const requests = vm.todo.filter((t) => t.why === "scope_request").map((t) => t.target);
  const pending = run?.requests_pending ?? 0;
  const reveal = (el: HTMLElement | null) => { el?.scrollIntoView?.({ block: "nearest" }); el?.focus(); };
  const head1 = `rb-h-${pid}`;
  // 立即重试之后马上重读一次退避（不等下一次轮询）
  const [retryTick, setRetryTick] = useState(0);

  const action = (a: RunAction) => {
    switch (a) {
      case "halt": return <HaltButton key={a} pid={pid} disabled={!writable} action="run-halt" short idle={run?.state !== "working"} />;
      case "hint": return <button key={a} type="button" className={btnClass("line", "sm")} data-action="run-hint" disabled={!writable} onClick={onHint}><MessageSquare aria-hidden="true" />指导</button>;
      case "retry": return <RetryNow key={a} pid={pid} disabled={!writable} onDone={() => setRetryTick((n) => n + 1)} />;
      case "answer": return <button key={a} type="button" className={btnClass("zhu", "sm")} data-action="run-answer" disabled={!writable || !primaryAsk} onClick={() => reveal(answerRef.current)}><MessageCircleQuestion aria-hidden="true" />回答</button>;
      case "close": return <CloseButton key={a} pid={pid} head={head} disabled={!writable} />;
      case "resume": return <button key={a} type="button" className={btnClass("ink", "sm")} data-action="run-resume" disabled={!writable} onClick={() => reveal(resumeRef.current)}><Play aria-hidden="true" />继续</button>;
      case "add": return <button key={a} type="button" className={btnClass("ink", "sm")} data-action="run-add" disabled={!writable} onClick={() => reveal(resumeRef.current)}><Play aria-hidden="true" />追加预算继续</button>;
      case "follow": return <button key={a} type="button" className={btnClass("line", "sm")} data-action="run-follow" disabled={!writable || !onFollow} onClick={onFollow}><MessageSquare aria-hidden="true" />追问</button>;
      case "feedback": return <FeedbackButtons key={a} pid={pid} head={head} disabled={!writable} />;
    }
  };

  return (
    <>
      <section className="runbar" data-runbar={line.key} data-tone={line.tone} data-stop={line.stop} data-pending={pending || undefined} aria-labelledby={head1}>
        <span className="rb-icon" aria-hidden="true"><Icon /></span>
        <p className="rb-head" id={head1} aria-live="polite" aria-atomic="true">
          <span className="sr-only">任务状态：</span><b data-run-head>{line.head}</b>
          {pending > 0 && <span className="rb-pend" data-run-pending> · {pending} 项访问申请等你批</span>}
        </p>
        <div className="rb-acts">{line.actions.map(action)}</div>
      </section>
      <div className="rb-body" ref={bodyRef} data-runbar-body={line.key} data-tone={line.tone} role="group" aria-labelledby={head1}>
        {stale && <p className="rb-stale t2" data-run-stale>{stale}：上面是那时的状态，现在可能已经变了。</p>}
        {asOf !== null && <p className="rb-stale t2" data-run-replay>回放：这是 seq {asOf} 时的状态；回放里不能操作。</p>}
        {line.note && <p className="rb-note" data-run-note>{line.note}</p>}
        {run?.state === "working" && <Doing lease={run.lease ?? null} asOf={asOf} {...doingSplit(vm)} />}
        {run?.state === "retrying" && <Retrying pid={pid} fails={run.fails ?? 0} live={live} tick={retryTick} />}
        {(run?.state === "working" || run?.state === "scheduling" || run?.state === "retrying") && <Meters vm={vm} />}
        {run?.state === "asked" && (primaryAsk
          ? <AskCard ref={answerRef} pid={pid} ask={primaryAsk} canWrite={writable} primary />
          : <p className="t2" data-run-ask-missing>读不到这条求助（{run.ask}）的内容：刷新再看。</p>)}
        {((run?.state === "halted" && !busy) || run?.state === "exhausted") && (
          <Resume ref={resumeRef} pid={pid} head={head} axis={run.state === "exhausted" ? run.axis ?? "usd_milli" : null} canWrite={writable} />
        )}
        {run?.state === "delivered" && onResult && (
          <p className="rb-note"><button type="button" className="k-link" data-action="run-result" onClick={onResult}>在“结果”里看这次交付</button>，采纳、不采纳，或者接着问。</p>
        )}
        {pending > 0 && <Requests pid={pid} ids={requests} count={pending} head={head} canWrite={writable} statementRef={vm.statementRef} working={run?.state === "working"} />}
        {openAsks.length > 0 && (
          <details className="rb-asks" data-run-other-asks>
            <summary>它还问了 {openAsks.length} 件事（没有停下等，在接着做别的）</summary>
            {openAsks.map((a) => <AskCard key={a.id} pid={pid} ask={a} canWrite={writable} />)}
          </details>
        )}
      </div>
    </>
  );
}

/** 计划里标“在做”的项分两份：交给了在做的子任务的（焚决 19 YH4），与主循环自己在做的。 */
function doingSplit(vm: ViewModel): { plan: PlanItem[]; subs: PlanItem[] } {
  const busy = new Set(runningSpawns(vm.spawns).map((x) => x.item));
  const doing = doingItems(vm.plan);
  // 子任务在做的项，计划里可能还没被它改成“在做”：照子任务的状态列，标题取计划
  const subs = vm.plan.filter((x) => busy.has(x.id)).sort((a, b) => a.id - b.id);
  return { plan: doing.filter((x) => !busy.has(x.id)), subs };
}

/** 在做时：它正在做的那一项。列了计划的，先写计划里标“在做”的项（17 §9.1），交给子任务在做的另起一行；再取在途会话
 * 最近的一句自述与正在跑的工具调用（与今日页同一来源）。没有计划工具的会话只有后两样。 */
function Doing({ lease, asOf, plan, subs }: { lease: string | null; asOf: number | null; plan: PlanItem[]; subs: PlanItem[] }) {
  const { api } = useServices();
  const [doc, setDoc] = useState<SessionActivity | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!lease) return;
    let alive = true;
    setDoc(null); setError(null);
    const pull = () => api.activity(lease, SUMMARY_ONLY, asOf).then((d) => { if (alive) { setDoc(d); setError(null); } }, (e: Error) => { if (alive) setError(e.message); });
    void pull();
    if (asOf !== null) return () => { alive = false; };
    const t = setInterval(() => { if (globalThis.document?.visibilityState !== "hidden") void pull(); }, AGENT_POLL_MS);
    return () => { alive = false; clearInterval(t); };
  }, [api, lease, asOf]);
  if (!lease) return null;
  const items = (xs: PlanItem[]) => xs.map((x, i) => (
    <span key={x.id}>{i > 0 && "；"}<b className="k-mono">第 {x.id} 项</b> <span className="reg-narrative-inline" data-register="narrative"><Plain text={x.title.value} /></span></span>
  ));
  const item = (plan.length > 0 || subs.length > 0) && (
    <>
      {plan.length > 0 && <p className="rb-item" data-run-plan-doing={plan.map((x) => x.id).join(",")}><span className="t2">正在做</span>{" "}{items(plan)}</p>}
      {subs.length > 0 && <p className="rb-subs" data-run-subs={subs.map((x) => x.id).join(",")}><span className="t2">子任务在做</span>{" "}{items(subs)}</p>}
    </>
  );
  if (error && !doc) return <>{item}<p className="rb-doing t2" data-run-doing="error">读不到它在做什么：<Plain text={error} /></p></>;
  if (!doc) return <>{item}<p className="rb-doing t2" data-run-doing="loading">读取它在做什么…</p></>;
  const say = doc.last_say?.text ?? null;
  return (
    <div className="rb-doing" data-run-doing="ok">
      {item}
      {say ? <p className="rb-say reg reg-narrative" data-register="narrative"><span className="t2">它说：</span><Plain text={say} /></p>
        : <p className="t2">刚开始，还没有说在做什么。</p>}
      {doc.now
        ? <p className="rb-now"><span className="t2">正在</span> <b className="k-mono">{doc.now.tool}</b> <code><Plain text={doc.now.gist} /></code></p>
        : say && <p className="rb-now t2">在想下一步</p>}
      {error && <p className="t2" data-run-doing-stale>刚才没读到更新：<Plain text={error} /></p>}
    </div>
  );
}

/** 出了故障、正在重试：原因与第几次重试、多久之后，取司南的退避读数（运行时事实，不在账里）。 */
function Retrying({ pid, fails, live, tick }: { pid: string; fails: number; live: boolean; tick: number }) {
  const { api } = useServices();
  const [view, setView] = useState<RetryView | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!live) return;
    let alive = true;
    const pull = () => api.retryView(pid).then((v) => { if (alive) { setView(v); setError(null); } }, (e: Error) => { if (alive) setError(e.message); });
    void pull();
    const t = setInterval(() => { if (globalThis.document?.visibilityState !== "hidden") void pull(); }, AGENT_POLL_MS);
    return () => { alive = false; clearInterval(t); };
  }, [api, pid, live, fails, tick]);
  if (!live) return <p className="rb-retry t2" data-run-retry="replay">连续 {fails} 个会话以故障结束。重试的安排是运行时的事，回放里看不到。</p>;
  if (error && !view) return <p className="rb-retry t2" data-run-retry="error">连续 {fails} 个会话以故障结束；读不到重试的安排：<Plain text={error} /></p>;
  if (!view) return <p className="rb-retry t2" data-run-retry="loading">读取重试的安排…</p>;
  const b = view.backoff;
  return (
    <p className="rb-retry" data-run-retry="ok">
      {b && <><span className="t2">原因：</span><Plain text={b.why} />；</>}
      <span data-run-retry-when>{retryLine(b, fails)}</span>
    </p>
  );
}

/** 立即重试：司南的运行时动作（POST …/retry），不是提议，不进事件账。回话几秒后自己收起（窄屏上它贴在吸顶的那一行下面）。 */
function RetryNow({ pid, disabled, onDone }: { pid: string; disabled: boolean; onDone: () => void }) {
  const { api } = useServices();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => {
    if (!msg) return;
    const t = setTimeout(() => setMsg(null), MSG_MS);
    return () => clearTimeout(t);
  }, [msg]);
  const go = async () => {
    setBusy(true); setMsg(null);
    try {
      await api.retryNow(pid);
      setMsg("已叫它马上重试");
      onDone();
    } catch (e) {
      const not = e instanceof ApiError && e.code === "not_backing_off";
      setMsg(not ? "它已经在重试了，不用再点" : rejectText(e as Error));
      if (not) onDone();
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <button type="button" className={btnClass("ink", "sm")} data-action="run-retry" disabled={disabled || busy} onClick={() => void go()}><RotateCw aria-hidden="true" />立即重试</button>
      {msg && <span className="rb-msg t2" role="status" data-run-retry-msg>{msg}</span>}
    </>
  );
}

/** 在做时的读数（§9.1）：已工作多久、花费与上限、距时限多久；有时限的题另写距截止多久。 */
function Meters({ vm }: { vm: ViewModel }) {
  const c = clockLine(vm.runClock, vm.nowTs);
  const cap = vm.budget.cap;
  return (
    <p className="rb-meters" data-run-meters>
      {c && <span data-meter="worked">已工作 <b className="num">{c.worked}</b></span>}
      <span data-meter="spent">已花 <b className="num">{usd(vm.budget.spent)}</b>{cap > 0 && <> / {usd(cap)}</>}</span>
      {c && <span data-meter="left" data-over={c.over || undefined}>{c.over ? "这一轮的时间已到上限" : <>距时限 <b className="num">{c.left}</b></>}</span>}
      {c?.deadline && <span data-meter="deadline">{c.deadline}</span>}
    </p>
  );
}

/** 继续（你叫停了、时间用完）与追加预算继续（金额或 token 用完）：follow_up，没有交付时由内核记成从哪一种停继续。 */
const Resume = forwardRef<HTMLInputElement, { pid: string; head: number; axis: RunState["axis"] | null; canWrite: boolean }>(function Resume({ pid, head, axis, canWrite }, ref) {
  const [text, setText] = useState("");
  const [add, setAdd] = useState("");
  const { busy, error, run } = useProposal(pid);
  const money = axis === "usd_milli", tokens = axis === "tokens";
  const amount = money ? Math.round(Number(add) * 1000) : tokens ? Math.round(Number(add)) : 0;
  const needAdd = money || tokens;
  const ok = text.trim() !== "" && (!needAdd || (Number.isFinite(amount) && amount > 0));
  const send = async () => {
    if (!ok) return;
    const op = ops.followUp(text.trim(), { seq: head }, money ? amount : undefined, tokens ? amount : undefined);
    if (await run([op], needAdd ? "追加预算继续" : "继续")) { setText(""); setAdd(""); }
  };
  return (
    <form className="rb-resume" data-run-resume={axis ?? "halted"} onSubmit={(e) => { e.preventDefault(); void send(); }}>
      {needAdd && (
        <label className="rb-add">{money ? "追加金额（美元）" : "追加 token（个）"}
          <input ref={ref} inputMode={money ? "decimal" : "numeric"} value={add} disabled={!canWrite || busy} data-field="run-add" placeholder={money ? "例如 5" : "例如 200000"} onChange={(e) => setAdd(e.target.value)} />
        </label>
      )}
      <label className="rb-say-in">说一句接着做什么
        <input ref={needAdd ? undefined : ref} value={text} maxLength={2000} disabled={!canWrite || busy} data-field="run-resume-text"
          placeholder="例如：接着把剩下的两项做完，先做数据迁移" onChange={(e) => setText(e.target.value)} />
      </label>
      <button type="submit" className={btnClass("ink", "sm")} data-action="run-resume-send" disabled={!canWrite || busy || !ok}><Play aria-hidden="true" />{needAdd ? "追加并继续" : "继续"}</button>
      {rejectText(error) && <p className="error" data-reject><Plain text={rejectText(error)!} /></p>}
    </form>
  );
});

/** 有申请等你批：在条上逐个展开现有的扩权卡（批、拒、改宽都在卡上）。 */
function Requests({ pid, ids, count, head, canWrite, statementRef, working }: { pid: string; ids: string[]; count: number; head: number; canWrite: boolean; statementRef: string; working: boolean }) {
  const [open, setOpen] = useState(false);
  const [k, setK] = useState(0);
  const at = Math.min(k, Math.max(0, ids.length - 1));
  const rid = ids[at];
  return (
    <div className="rb-req" data-run-requests={count}>
      <p className="rb-req-h">
        <ShieldAlert aria-hidden="true" />
        <span><b>有 {count} 项访问申请在等你批</b>{working ? "；智能体在继续做别的" : ""}</span>
        <button type="button" className={btnClass(open ? "line" : "zhu", "sm")} data-action="run-requests" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "收起" : "逐个批"}</button>
      </p>
      {open && rid && (
        <div className="rb-req-card">
          {ids.length > 1 && (
            <p className="rb-req-nav t2">
              第 {at + 1} / {ids.length} 项
              <button type="button" className={btnClass("bare", "sm")} data-action="run-req-prev" disabled={at === 0} onClick={() => setK(at - 1)}>上一项</button>
              <button type="button" className={btnClass("bare", "sm")} data-action="run-req-next" disabled={at >= ids.length - 1} onClick={() => setK(at + 1)}>下一项</button>
            </p>
          )}
          <ScopeCard key={rid} pid={pid} requestId={rid} head={head} canWrite={canWrite} statementRef={statementRef} />
        </div>
      )}
    </div>
  );
}
