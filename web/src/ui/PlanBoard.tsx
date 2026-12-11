// 进度板（执行模型重做 17 §9.3；焚决 19 YH3）：状态条下面一块，一行一个计划项。计划是做完模型的题里求解会话写进账的
// （体质修炼 010），这里只排版服务端给的 goal.plan 与账里的 plan 事件：状态、那一句话、什么时候改的都原样取，不推断进度。
// 状态用文字加图形两样表示，不只靠颜色。项多时折成计数，卡住的与在做的始终展开。点开一行看那一句话的全文、
// 支撑的留档、这一项的历次更新，并能跳到过程里那一条。回放时是那一刻的计划，按钮不可用。
// 还没列计划时不出这一块：一期的会话没有计划工具，分不清“还没列”与“不会列”，不写一句会一直挂着的“还没有列出计划”。
// 交给子任务的项（体质修炼 011，焚决 19 YH4）在那一行后面标一个记号：最后分出的那个子任务此刻的状态（内核从租约派生），
// 点开看历次交给子任务的交代、分到的钱、花了多少、时限与结局。
import { useId, useState } from "react";
import { ChevronRight, Circle, CircleCheck, CircleDot, CircleAlert, GitFork, MessageSquare } from "lucide-react";
import type { Event, PlanItem, Spawn } from "../api/types";
import { btnClass } from "../kit";
import { agoWord, countLine, lastSpawn, PLAN_WORD, planCounts, planHistory, planRows, SPAWN_WORD, spawnsOf, subEndWord, timeBoxWord, type PlanState } from "../model/plan";
import { usd } from "../model/text";
import type { ViewModel } from "../model/viewmodel";
import { Plain, Text } from "./registers";

const ICON: Record<PlanState, typeof Circle> = { todo: Circle, doing: CircleDot, done: CircleCheck, stuck: CircleAlert };

type Props = {
  vm: ViewModel;
  /** 本题到视图所在序号的事件（历次更新从里面挑）；还没读到为 null。 */
  events: Event[] | null;
  /** 能不能写（链头、实时、有人的令牌、没关）。卡住那一行的“指导”只在能写时可用。 */
  writable: boolean;
  onHint: () => void;
  /** 跳到过程里那一条（trace 的条目键 e<seq>）。 */
  onLocate: (key: string) => void;
  /** 看一份留档。 */
  onRef: (id: string) => void;
};

export function PlanBoard({ vm, events, writable, onHint, onLocate, onRef }: Props) {
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState<Set<number>>(() => new Set());
  const hid = useId();
  if (vm.plan.length === 0) return null;
  const counts = planCounts(vm.plan);
  const { shown, folded } = planRows(vm.plan, all);
  const foldedN = folded.done + folded.todo;
  const last = vm.plan.reduce((a, b) => (b.seq > a.seq ? b : a));
  const toggle = (id: number) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  return (
    <section className="plan" data-plan aria-labelledby={hid}>
      <header className="plan-h">
        <h2 id={hid}>计划</h2>
        <span className="plan-counts" data-plan-counts>{countLine(counts)}</span>
        <span className="t2" data-plan-updated>更新于 {agoWord(vm.nowTs, last.ts)}</span>
        <span className="grow" />
        {(foldedN > 0 || all) && (
          <button type="button" className={btnClass("bare", "sm")} data-action="plan-all" aria-pressed={all} onClick={() => setAll(!all)}>
            {all ? "只列在做与卡住的" : `全部列出（${vm.plan.length} 项）`}
          </button>
        )}
      </header>
      {shown.length > 0 ? (
        <ol className="plan-rows">
          {shown.map((x) => (
            <Row key={x.id} x={x} vm={vm} events={events} open={open.has(x.id)} onToggle={() => toggle(x.id)}
              writable={writable} onHint={onHint} onLocate={onLocate} onRef={onRef} />
          ))}
        </ol>
      ) : (
        <p className="t2 plan-none" data-plan-none>没有在做或卡住的项。</p>
      )}
      {foldedN > 0 && (
        <p className="t2 plan-fold" data-plan-folded>
          另有{[folded.done ? ` ${folded.done} 项已完成` : "", folded.todo ? ` ${folded.todo} 项没开始` : ""].filter(Boolean).join("、")}，折起来了。
        </p>
      )}
    </section>
  );
}

function Row({ x, vm, events, open, onToggle, writable, onHint, onLocate, onRef }: {
  x: PlanItem; vm: ViewModel; events: Event[] | null; open: boolean; onToggle: () => void;
} & Pick<Props, "writable" | "onHint" | "onLocate" | "onRef">) {
  const Icon = ICON[x.state];
  const more = useId();
  const word = PLAN_WORD[x.state];
  const sp = lastSpawn(vm.spawns, x.id);
  return (
    <li className="plan-row" data-plan-item={x.id} data-state={x.state}>
      <div className="plan-line">
        <button type="button" className="plan-tog" aria-expanded={open} aria-controls={more} data-action="plan-open" onClick={onToggle}>
          <ChevronRight className="plan-chev" aria-hidden="true" />
          <span className="plan-st" data-plan-state={x.state}><Icon aria-hidden="true" />{word}</span>
          <span className="plan-n k-mono">第 {x.id} 项</span>
          <span className="plan-t reg-narrative-inline" data-register="narrative"><Plain text={x.title.value} /></span>
          {x.note.value && <span className="plan-note t2 reg-narrative-inline" data-register="narrative"><Plain text={x.note.value} /></span>}
          <span className="plan-ago t2">{agoWord(vm.nowTs, x.ts)}</span>
        </button>
        {sp && (
          <span className="plan-sub" data-plan-spawn={sp.id} data-spawn-state={sp.state}>
            <GitFork aria-hidden="true" />{SPAWN_WORD[sp.state]}
          </span>
        )}
        {x.state === "stuck" && (
          <button type="button" className={btnClass("line", "sm")} data-action="plan-hint" disabled={!writable} onClick={onHint}
            aria-label={`给第 ${x.id} 项指导`}><MessageSquare aria-hidden="true" />指导</button>
        )}
      </div>
      {open && <More id={more} x={x} vm={vm} events={events} onLocate={onLocate} onRef={onRef} />}
    </li>
  );
}

function More({ id, x, vm, events, onLocate, onRef }: { id: string; x: PlanItem; vm: ViewModel; events: Event[] | null } & Pick<Props, "onLocate" | "onRef">) {
  const hist = planHistory(events, x.id);
  const subs = spawnsOf(vm.spawns, x.id);
  return (
    <div className="plan-more" id={id} data-plan-more={x.id}>
      {x.note.value ? <Text t={x.note} /> : <p className="t2">它还没有对这一项说过什么。</p>}
      {subs.length > 0 && <Subs subs={subs} vm={vm} onLocate={onLocate} />}
      {x.refs.length > 0 && (
        <p className="plan-refs" data-plan-refs><span className="t2">依据</span>
          {x.refs.map((r) => <button key={r.id} type="button" className="k-link k-mono" data-ref={r.id} onClick={() => onRef(r.id)}>{r.id}</button>)}
        </p>
      )}
      <div className="plan-hist">
        <p className="t2">这一项的历次更新</p>
        {events === null ? <p className="t2" data-plan-history="loading">读取中…</p> : hist.length === 0 ? <p className="t2" data-plan-history="none">账里没读到（只列到当前序号为止）。</p> : (
          <ol data-plan-history="ok">
            {hist.map((h) => (
              <li key={h.seq} data-plan-update={h.seq}>
                <span className="t2 k-mono">{agoWord(vm.nowTs, h.ts)}</span>
                {h.state ? <b>{PLAN_WORD[h.state]}</b> : <b>改了说明</b>}
                {h.title !== undefined && h.title !== x.title.value && <span className="t2">（当时叫 <Plain text={h.title} />）</span>}
                {h.note ? <span className="reg-narrative-inline" data-register="narrative"><Plain text={h.note} /></span> : null}
              </li>
            ))}
          </ol>
        )}
      </div>
      <p><button type="button" className="k-link" data-action="plan-locate" onClick={() => onLocate(`e${x.seq}`)}>在过程里看最后一次更新</button></p>
    </div>
  );
}

/** 这一项交给子任务的经过：每分一次一条。交代是主循环写的（语域“叙述”）；钱、花费、时限、结局原样取自 goal.spawns。 */
function Subs({ subs, vm, onLocate }: { subs: Spawn[]; vm: ViewModel } & Pick<Props, "onLocate">) {
  return (
    <div className="plan-subs" data-plan-subs>
      <p className="t2">交给子任务</p>
      <ol>
        {subs.map((sp) => {
          const box = timeBoxWord(sp.wall_s);
          return (
            <li key={sp.id} data-plan-sub={sp.id} data-spawn-state={sp.state}>
              <p className="plan-sub-h">
                <b>{SPAWN_WORD[sp.state]}</b>
                <span className="k-mono t2">{sp.id}</span>
                <span className="t2">{agoWord(vm.nowTs, sp.ts)}分出</span>
                <span data-plan-sub-money>{sp.usd_milli !== undefined ? `分到 ${usd(sp.usd_milli)}` : "从钱池领"}{sp.spent_usd_milli !== undefined ? <span className="t2">，花了 {usd(sp.spent_usd_milli)}</span> : null}</span>
                {box && <span className="t2" data-plan-sub-box>{box}</span>}
                {sp.outcome && sp.state === "failed" && <span className="t2" data-plan-sub-outcome>（{subEndWord(sp.outcome)}）</span>}
              </p>
              <Text t={sp.brief} />
              <p className="plan-sub-go">
                <button type="button" className="k-link" data-action="plan-sub-locate" onClick={() => onLocate(`e${sp.seq}`)}>在过程里看分出它的那一步</button>
                {sp.sub_lease && <button type="button" className="k-link" data-action="plan-sub-lease" onClick={() => onLocate(`e${sp.sub_lease!.slice(2)}`)}>看它的会话</button>}
              </p>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
