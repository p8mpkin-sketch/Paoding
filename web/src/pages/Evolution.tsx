// 能力配置的演进读数（焚决 04 §7；界面用词照 fenjue-ui v0.3：功法→能力配置、品阶→版本 vN、炼档→集成记录、
// 火莲/合炼/并火/反噬→新增能力/全面提升/无增益/回归、常设留出→Holdout 对照）。
// 数据：GET /v1/evolution（组装根按每道题开题时记下的功法版本分组、分臂，FJ6）。只读：读数不驱动任何按钮的默认值，
// 回滚与评审是人的决定，这一页不给按钮。
import { Fragment, useEffect, useState } from "react";
import type { EvoCells, EvoDossier, EvoTrialRecord, EvoGateState, EvoHoldout, EvoOutcome, EvoPair, EvoReading, EvoStats, EvoStatus, Evolution as EvolutionDoc } from "../api/evolution-types";
import { useServices } from "../app/context";
import { Mast } from "../kit";
import { plain } from "../model/analysis";
import { shortHash, usd } from "../model/text";
import { HBars, Tile } from "../ui/Charts";
import { Plain } from "../ui/registers";
import { CapTabs, useAnalyses, waitingOf } from "./Analyses";

const POLL_MS = 30_000;
export const SLOT_WORD: Record<string, string> = {
  H1: "会话策略", H2: "调度编排", H3: "工具集", H4: "上下文管理", H5: "知识检索", H6: "可观测性", H7: "结果呈现", H8: "任务解析",
};
export const OUTCOME_WORD: Record<EvoOutcome, string> = { huolian: "新增能力", helian: "全面提升", buji: "不及原方案", binghuo: "无增益", fanshi: "回归" };
const OUTCOME_NOTE: Record<EvoOutcome, string> = {
  huolian: "出现了基线与外部方案都没有的能力：采纳，版本加一",
  helian: "同一指标上胜过基线与外部方案：采纳，版本加一",
  buji: "同等条件下在目标指标上不如被集成的原方案：不采纳",
  binghuo: "没有超出两者：不采纳",
  fanshi: "内核测试不过或基线保障指标退步：不采纳",
};
const STEPS = ["发现", "抽象", "映射", "内核测试", "对照评估", "评审"] as const;
const STATUS: Record<EvoStatus, { word: string; step: number; tone: "wait" | "ok" | "off" | "ink" }> = {
  identified: { word: "已发现", step: 1, tone: "ink" },
  distilled: { word: "已抽象", step: 2, tone: "ink" },
  placed: { word: "待立项评审", step: 3, tone: "wait" },
  design_approved: { word: "已立项", step: 3, tone: "ink" },
  trialed: { word: "内核测试已过", step: 4, tone: "ink" },
  readings_ready: { word: "待评审", step: 5, tone: "wait" },
  adopted: { word: "已采纳", step: 6, tone: "ok" },
  rejected: { word: "未采纳", step: 6, tone: "ink" },
  reverted: { word: "已回滚", step: 6, tone: "off" },
};
const KIND_WORD: Record<string, string> = { 新生: "新增", 异火: "外部方案优势", 本火: "基线保障", 共有: "通用指标" };
/** 原方案对照（03 §3.1、现行设计 4.4）：两个记号公开显示，过了的不挂。 */
const GATE_WORD: Record<EvoGateState, { word: string; tone: string; note: string }> = {
  passed: { word: "已过", tone: "ok", note: "同等条件下，融合方案在目标指标上不比被集成的原方案差" },
  unjudged: { word: "未判", tone: "wait", note: "还没有一次在同等条件下判出来的结果（原方案还跑不了、样本不够、条件不对等等）；结论最高“全面提升”，条件具备后补判" },
  failed: { word: "未过", tone: "bad", note: "判了，输了：融合方案比原方案落后超过噪声底；只有之后的一次通过能摘掉" },
};
const MARK_NOTE: Record<string, string> = { 原形门未判: GATE_WORD.unjudged.note, 原形门未过: GATE_WORD.failed.note };
/** 成对比较的两边（03 §3.1）。 */
const PAIR_WORD: Record<EvoPair, string> = { "F:A0": "融合方案 对 原方案", "F:B": "融合方案 对 基线", "F:A1": "融合方案 对 外部方案移植", "B:B1": "基线 对 基线复跑" };
const PAIR_ORDER: EvoPair[] = ["F:B", "F:A1", "F:A0", "B:B1"];
const ARM_WORD: Record<string, string> = { B: "基线", B1: "基线复跑", A1: "外部方案移植", F: "融合方案", A0: "原方案" };
const ARM_ORDER = ["B", "B1", "A1", "F", "A0"];
/** 读数表的各条臂；只列这份记录里有数的那几条。 */
const ARM_COLS: [keyof EvoReading, string][] = [["B", "基线"], ["B1", "基线复跑"], ["A1", "外部方案移植"], ["F", "融合方案"], ["A0", "原方案"]];
const FEW = 10; // 每臂已结束的任务少于这个数时只提示“样本少”，不下结论（界面提示，不是告警门槛）

const pct = (x: number | null) => (x === null ? "—" : `${Math.round(x * 100)}%`);
const mins = (s: number | null) => (s === null ? "—" : s < 60 ? `${s} 秒` : `${(s / 60).toFixed(1).replace(/\.0$/, "")} 分`);
const money = (m: number | null) => (m === null ? "—" : usd(m));
const short = (d: string | null) => (d ? `${d.slice(0, 5)}…${d.slice(-4)}` : "—");
const num = (x: number | string | undefined) => (x === undefined ? "—" : String(x));

/** 记号：原方案对照未判 / 未过（界面用词：原形门 → 原方案对照）。 */
export function Mark({ mark }: { mark: string }) {
  return <span className={`ev-mark ${mark.endsWith("未过") ? "bad" : "wait"}`} data-ev-mark={mark} title={MARK_NOTE[mark]}>{plain(mark)}</span>;
}

function useEvolution(): { doc: EvolutionDoc | null; error: string | null } {
  const { api } = useServices();
  const [doc, setDoc] = useState<EvolutionDoc | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      api.evolution().then((d) => { if (alive) { setDoc(d); setError(null); } }, (e: unknown) => { if (alive) setError(e instanceof Error ? e.message : String(e)); });
    };
    load();
    const t = setInterval(load, POLL_MS);
    return () => { alive = false; clearInterval(t); };
  }, [api]);
  return { doc, error };
}

function Steps({ status }: { status: EvoStatus }) {
  const s = STATUS[status];
  return (
    <span className="ev-steps" role="img" aria-label={`流程走到第 ${s.step} 步（共 ${STEPS.length} 步）：${STEPS[s.step - 1]}`} title={STEPS.join(" → ")}>
      {STEPS.map((w, i) => <b key={w} className={i + 1 < s.step ? "done" : i + 1 === s.step ? `at ${s.tone}` : undefined} />)}
    </span>
  );
}

function Dot({ tone, children }: { tone: string; children: React.ReactNode }) {
  return <span className={`ev-dot ${tone}`}><i aria-hidden="true" />{children}</span>;
}

function DossierRow({ d }: { d: EvoDossier }) {
  const [open, setOpen] = useState(false);
  const s = STATUS[d.status];
  const v = d.verdict;
  return (
    <Fragment>
      <tr data-ev-dossier={d.dossier}>
        <td className="k-mono">{d.dossier}</td>
        <td>
          <button type="button" className="ev-name" aria-expanded={open} data-action="ev-dossier" onClick={() => setOpen(!open)}><Plain text={d.title} /></button>
          <div className="t2">{d.slot ? `${SLOT_WORD[d.slot] ?? d.slot} · ` : ""}<span className="k-mono">{d.fire ?? "—"}</span>{d.replaces.length ? <> 替换 <span className="k-mono">{d.replaces.join("、")}</span></> : null}</div>
        </td>
        <td><Steps status={d.status} /></td>
        <td><Dot tone={s.tone}>{s.word}</Dot></td>
        <td data-ev-outcome={v?.outcome ?? d.outcome_proposed ?? ""}>
          {v ? OUTCOME_WORD[v.outcome] : d.outcome_proposed ? `${OUTCOME_WORD[d.outcome_proposed]}（提议）` : "还没有读数"}
          {v?.jie !== undefined && d.status === "adopted" ? <span className="t2"> · 记为 v{v.jie}</span> : null}
          {v?.installed ? <span className="t2"> · {v.installed}</span> : null}
          {d.gate_mark ? <> <Mark mark={d.gate_mark} /></> : null}
        </td>
        <td className="t2">{v ? `${v.by} · ${v.date}` : "—"}</td>
        <td className="r k-mono">{d.kernel_lines_changed === null ? "—" : `${d.kernel_lines_changed} 行`}</td>
      </tr>
      {open && (
        <tr className="ev-more" data-ev-more={d.dossier}>
          <td />
          <td colSpan={6}><DossierMore d={d} /></td>
        </tr>
      )}
    </Fragment>
  );
}

/** 一份集成记录的结局与依据（18 U4）：结论与理由、原方案对照、试火记录、各维读数与成对比较。只读。 */
function DossierMore({ d }: { d: EvoDossier }) {
  const v = d.verdict;
  const cols = ARM_COLS.filter(([k]) => d.readings.some((r) => r[k] !== undefined));
  const hasM = d.readings.some((r) => r.m !== undefined);
  const hasY = d.readings.some((r) => r.yuanxing !== undefined);
  const paired = d.readings.filter((r) => r.pairs && Object.keys(r.pairs).length);
  const why = d.outcome_why ?? [];
  const t = d.trial;
  return (
    <div className="ev-more-body">
      {(v || d.outcome_proposed) && (
        <section data-ev-verdict>
          <h4>结论</h4>
          {v ? (
            <p>
              <b>{OUTCOME_WORD[v.outcome]}</b><span className="t2"> · 评审 {v.by} · {v.date}</span>
              {v.system && v.system !== v.outcome ? <span className="t2"> · 系统判出的是“{OUTCOME_WORD[v.system]}”，评审只能等于或低于它</span> : null}
            </p>
          ) : <p><b>{OUTCOME_WORD[d.outcome_proposed!]}</b><span className="t2">（系统提议，等你评审）</span></p>}
          {v?.installed ? <p className="t2" data-ev-installed>装入方式：{v.installed}，不加版本号、不计入成功的集成{v.mark ? <>；<Mark mark={v.mark} /></> : null}</p> : null}
          {why.length > 0 && (
            <ul className="ev-why" data-ev-why aria-label="系统判定的理由">{why.map((w, i) => <li key={i}><Plain text={plain(w)} /></li>)}</ul>
          )}
        </section>
      )}
      {d.gate && (
        <section data-ev-gate={d.gate.state}>
          <h4>原方案对照 <span className={`ev-mark ${GATE_WORD[d.gate.state].tone}`}>{GATE_WORD[d.gate.state].word}</span></h4>
          <p className="t2">{GATE_WORD[d.gate.state].note}。</p>
          {d.gate.why.length > 0 && <ul className="ev-why">{d.gate.why.map((w, i) => <li key={i}><Plain text={plain(w)} /></li>)}</ul>}
        </section>
      )}
      {t && (
        <section data-ev-trial>
          <h4>试火记录</h4>
          <p>
            读数出自试火记录 <span className="k-mono" title={t.hash}>{t.hash ? shortHash(t.hash) : "—"}</span>
            <span className="t2">（计划 <span className="k-mono" title={t.plan_hash}>{t.plan_hash ? shortHash(t.plan_hash) : "—"}</span>
              {t.items !== undefined ? `，${t.items} 个题次` : ""}{t.cost_usd_milli !== undefined ? `，花费 ${usd(t.cost_usd_milli)}` : ""}）</span>。一份计划只判一次。
          </p>
          {t.canaries && <p className="t2" data-ev-canaries>出结论之前，三只金丝雀对着这一版试火台（<span className="k-mono">{t.canaries.bench ?? "—"}</span>）都判对了：{t.canaries.records} 份金丝雀记录。</p>}
          <p className="t2">原件留在跑试火的那台电脑上（逐臂的模型与版本、逐题次的结论），仓库里只存它的哈希。</p>
          <TrialOriginal no={d.dossier} />
        </section>
      )}
      <section>
        <h4>各维读数</h4>
        {d.readings.length > 0 ? (
          <div className="rd-tbl">
            <table className="mini" aria-label={`集成记录 ${d.dossier} 的对照读数`}>
              <thead><tr><th>指标</th><th>类别</th>{cols.map(([k, w]) => <th key={k} className="r">{w}</th>)}<th className="r">门槛</th>{hasM && <th className="r">噪声底</th>}<th>判</th>{hasY && <th>对原方案</th>}</tr></thead>
              <tbody>
                {d.readings.map((r) => (
                  <tr key={r.dim} data-ev-reading={r.dim}>
                    <td><Plain text={plain(r.dim)} />{r.target ? <span className="t3">（吸收目标，按成对比较）</span> : null}</td>
                    <td>{KIND_WORD[r.kind] ?? r.kind}</td>
                    {cols.map(([k]) => <td key={k} className="r k-mono">{r.target ? "—" : num(r[k] as number | string | undefined)}</td>)}
                    <td className="r k-mono">{num(r.gate)}</td>
                    {hasM && <td className="r k-mono">{num(r.m)}</td>}
                    <td>{r.verdict ? plain(r.verdict) : "—"}</td>
                    {hasY && <td>{r.yuanxing ?? "—"}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <p className="t2">还没有登记读数。</p>}
      </section>
      {paired.map((r) => (
        <section key={r.dim} data-ev-pairs={r.dim}>
          <h4>成对比较：<Plain text={plain(r.dim)} /> <span className="t2">同一项任务两边各跑一次{r.n ? `；预登记样本 ${r.n} 题次` : ""}{r.m !== undefined ? `；噪声底 ${r.m}` : ""}</span></h4>
          <div className="rd-tbl">
            <table className="mini" aria-label={`${plain(r.dim)} 的成对比较`}>
              <thead><tr><th>两边</th><th className="r">都过</th><th className="r">只有前者过</th><th className="r">只有后者过</th><th className="r">都没过</th><th className="r">前者多过</th></tr></thead>
              <tbody>
                {PAIR_ORDER.filter((k) => r.pairs![k]).map((k) => {
                  const c = r.pairs![k] as EvoCells;
                  const net = c.first - c.second;
                  return <tr key={k} data-ev-pair={k}><td>{PAIR_WORD[k]}</td><td className="r k-mono">{c.both}</td><td className="r k-mono">{c.first}</td><td className="r k-mono">{c.second}</td><td className="r k-mono">{c.neither}</td><td className="r k-mono">{net > 0 ? `+${net}` : net < 0 ? `−${-net}` : "0"}</td></tr>;
                })}
              </tbody>
            </table>
          </div>
        </section>
      ))}
      {v?.conditions?.length ? <p className="t2">附加条件：{v.conditions.join("；")}</p> : null}
      {d.reverts.map((r, i) => <p key={i} className="t2">回滚{r.date ? `（${r.date}${r.by ? ` · ${r.by}` : ""}）` : ""}：<Plain text={r.why ?? ""} />{r.back_to ? <> → <span className="k-mono">{r.back_to}</span></> : null}</p>)}
    </div>
  );
}

/** 本机的试火记录原件（GET /v1/evolution/records/{档号}）：核过哈希才显示逐臂与逐题。点开集成记录时读一次。 */
function TrialOriginal({ no }: { no: string }) {
  const { api } = useServices();
  const [got, setGot] = useState<EvoTrialRecord | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    api.evolutionRecord(no).then((x) => { if (alive) setGot(x); }, (e: unknown) => { if (alive) setError(e instanceof Error ? e.message : String(e)); });
    return () => { alive = false; };
  }, [api, no]);
  if (error) return <p className="t2" data-ev-original="error">读不到本机原件：<Plain text={error} /></p>;
  if (!got) return <p className="t3" data-ev-original="loading">读本机原件…</p>;
  if (got.state !== "ok" || !got.record) return <p className="t2" data-ev-original={got.state}><Plain text={got.detail ?? ""} /></p>;
  const r = got.record;
  const rank = (arm: string) => (ARM_ORDER.includes(arm) ? ARM_ORDER.indexOf(arm) : ARM_ORDER.length);
  const arms = [...r.arms].sort((a, b) => rank(a.arm) - rank(b.arm));
  const qs = [...new Set(r.items.map((x) => x.q))].sort();
  const cell = (arm: string, q: string) => {
    const mine = r.items.filter((x) => x.arm === arm && x.q === q);
    if (!mine.length) return { text: "—", ok: false };
    const n = mine.filter((x) => x.passed).length;
    return mine.length === 1 ? { text: n ? "过" : "没过", ok: n > 0 } : { text: `${n}/${mine.length}`, ok: n === mine.length };
  };
  return (
    <div className="ev-original" data-ev-original="ok">
      <p className="t2">
        本机原件，哈希与集成记录里记的一致：{r.purpose ?? "—"}，{r.status === "complete" ? "跑完了" : "中途停了"}；任务集 <Plain text={r.questions?.set ?? "—"} />；
        盲判 {r.judge.model ?? "—"} {r.judge.version ?? ""}；试火台 <span className="k-mono">{r.bench ?? "—"}</span>{r.reuse ? `；${r.reuse} 条臂复用了别的批次` : ""}。
      </p>
      {r.note && <p className="t2"><Plain text={plain(r.note)} /></p>}
      <div className="rd-tbl">
        <table className="mini" aria-label={`集成记录 ${no} 的试火记录：逐臂`}>
          <thead><tr><th>臂</th><th>模型</th><th>版本</th><th>配置摘要</th><th className="r">题次</th><th className="r">过线</th><th className="r">过线率</th><th className="r">花费</th></tr></thead>
          <tbody>
            {arms.map((a) => (
              <tr key={a.arm} data-ev-arm={a.arm}>
                <td>{ARM_WORD[a.arm] ?? a.arm}</td><td><Plain text={a.model ?? "—"} /></td><td className="k-mono">{a.version ?? "—"}</td>
                <td className="k-mono" title={a.digest ?? undefined}>{a.digest ? shortHash(a.digest) : "—"}</td>
                <td className="r k-mono">{a.attempts}</td><td className="r k-mono">{a.passed}</td><td className="r k-mono">{pct(a.attempts ? a.passed / a.attempts : null)}</td>
                <td className="r k-mono">{usd(a.cost_usd_milli)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <details className="ev-items" data-ev-items>
        <summary>逐项结论（{qs.length} 项 × {arms.length} 条臂）</summary>
        <div className="rd-tbl">
          <table className="mini" aria-label={`集成记录 ${no} 的试火记录：逐项结论`}>
            <thead><tr><th>编号</th>{arms.map((a) => <th key={a.arm}>{ARM_WORD[a.arm] ?? a.arm}</th>)}</tr></thead>
            <tbody>
              {qs.map((q) => (
                <tr key={q} data-ev-q={q}>
                  <td className="k-mono">{q}</td>
                  {arms.map((a) => { const c = cell(a.arm, q); return <td key={a.arm} className={c.ok ? "ev-pass" : "ev-fail"}>{c.text}</td>; })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

function diff(a: number | null, b: number | null, fmt: (x: number) => string): string {
  if (a === null || b === null) return "—";
  const d = a - b;
  return d === 0 ? "持平" : `${d > 0 ? "+" : "−"}${fmt(Math.abs(d))}`;
}

function HoldoutCard({ h, permille }: { h: EvoHoldout; permille: number }) {
  const few = h.main.closed < FEW || h.held.closed < FEW;
  const rows: [string, string, (s: EvoStats) => string, string][] = [
    ["任务", "tasks", (s) => String(s.tasks), String(h.main.tasks - h.held.tasks)],
    ["已结束", "closed", (s) => String(s.closed), "—"],
    ["做成率", "done-rate", (s) => pct(s.done_rate), diff(h.main.done_rate, h.held.done_rate, (x) => `${Math.round(x * 100)} 个百分点`)],
    ["平均花费", "avg-spent", (s) => money(s.avg_spent_usd_milli), diff(h.main.avg_spent_usd_milli, h.held.avg_spent_usd_milli, usd)],
    ["平均用时", "avg-wall", (s) => mins(s.avg_wall_s), diff(h.main.avg_wall_s, h.held.avg_wall_s, (x) => mins(x))],
  ];
  return (
    <section className="ev-hold" data-ev-holdout={`${h.slot}:${h.holdout}`}>
      <h4>
        {SLOT_WORD[h.slot] ?? h.slot}：<span className="k-mono">{h.active}</span> 对照 <span className="k-mono">{h.holdout}</span>
        <span className="t2">{h.dossier ? ` · 集成记录 ${h.dossier}` : ""} · {h.live ? `此刻按 ${permille / 10}% 分给上一版` : "已撤下（只剩历史读数）"}</span>
      </h4>
      <table className="mini" aria-label={`${SLOT_WORD[h.slot] ?? h.slot} 的 Holdout 对照`}>
        <thead><tr><th>指标</th><th className="r">采纳的方案</th><th className="r">Holdout（上一版）</th><th className="r">差值</th></tr></thead>
        <tbody>
          {rows.map(([w, k, f, d]) => <tr key={k} data-ev-metric={k}><td>{w}</td><td className="r k-mono">{f(h.main)}</td><td className="r k-mono">{f(h.held)}</td><td className="r k-mono">{k === "tasks" ? "—" : d}</td></tr>)}
        </tbody>
      </table>
      {few && <p className="ev-few" data-ev-few>样本少：两臂各要有 {FEW} 个以上已结束的任务再看差值，现在是 {h.main.closed} 与 {h.held.closed}。</p>}
      {h.retire_signal && <p className="t2">该撤下的信号：<Plain text={h.retire_signal} /></p>}
      {h.control_arm && <p className="t2">对照臂：<Plain text={h.control_arm} /></p>}
    </section>
  );
}

export function Evolution() {
  const { doc, error } = useEvolution();
  const an = useAnalyses(30_000);
  if (error && !doc) return <p className="error">读不到演进读数：<Plain text={error} /></p>;
  if (!doc) return <p className="muted">读取中…</p>;
  const cur = doc.current;
  const slots = Object.keys(cur.fires).length;
  const inUse = Object.values(cur.fires).reduce((a, x) => a + x.length, 0);
  const holds = doc.holdout.filter((h) => h.live).length;
  const live = doc.versions.find((v) => v.current);
  const byDossier = new Map(doc.dossiers.map((d) => [d.dossier, d]));
  const tasksAt = (jie: number) => doc.versions.filter((v) => v.jie === jie).reduce((a, v) => a + v.tasks, 0);
  const pending = doc.dossiers.filter((d) => !d.verdict && (d.status === "readings_ready" || d.status === "placed"));
  const t = doc.outcomes;

  return (
    <div className="evolution" data-page="evolution">
      <Mast title={<>能力配置 <span className="ev-ver" data-ev-version>v{cur.jie}</span></>}
        dek="每集成一个外部方案，先过内核不变量测试，再与基线、外部方案移植分别对照，优于两者才采纳，版本号加一。这一页只读：回滚与评审由你决定。" />
      <CapTabs cur="evolution" waiting={an.data ? waitingOf(an.data.items).length : undefined} />
      {pending.length > 0 && (
        <p className="ev-ask" data-ev-pending>{pending.map((d) => `集成记录 ${d.dossier}「${d.title}」${STATUS[d.status].word}`).join("；")}。</p>
      )}

      <section className="rd-tiles" aria-label="指标">
        <Tile label="当前版本" value={`v${cur.jie}`} sub={`${short(cur.digest)} · ${slots} 个模块槽、${inUse} 个模块在用、${holds} 处 Holdout 对照`} data="ev-version" />
        <Tile label="集成记录" value={t.decided} sub={`已评审 · 待评审 ${t.pending} · 已回滚 ${t.reverted}`} data="ev-decided" />
        <Tile label="Holdout 比例" value={`${cur.holdout_permille / 10}%`} sub="采纳新方案后，按任务编号把这一份留给上一版，持续对照" data="ev-permille" />
        <Tile label="本版本的任务" value={live?.tasks ?? 0} sub={live ? `做成率 ${pct(live.done_rate)} · 进行中 ${live.open}` : "这一版下还没有开过任务"} data="ev-live-tasks" />
      </section>

      <section className="rd-sec">
        <h3>版本历史 <span className="t2">只追加，回滚也记一行；任务按开始时锁定的版本归属</span></h3>
        <div className="rd-tbl">
          <table className="mini wide" data-ev-history>
            <thead><tr><th>版本</th><th>变化</th><th>集成记录</th><th>结论</th><th className="r">内核改动</th><th className="r">在这一版开始的任务</th></tr></thead>
            <tbody>
              {doc.history.map((h, i) => {
                const d = h.dossier ? byDossier.get(h.dossier) : undefined;
                return (
                  <tr key={i} data-ev-jie={h.jie} className={h.reverts ? "ev-revert" : undefined}>
                    <td className="k-mono">v{h.jie}</td>
                    <td><Plain text={plain(h.change)} />{h.reverts ? <span className="t2"> · 回滚集成记录 {h.reverts}</span> : h.replaces ? <span className="t2"> · 替换 <span className="k-mono">{h.replaces}</span></span> : null}{h.mark ? <> <Mark mark={h.mark} /></> : null}</td>
                    <td className="k-mono">{h.dossier ?? h.reverts ?? "—"}</td>
                    <td>{h.reverts ? "回滚" : d?.verdict ? `${OUTCOME_WORD[d.verdict.outcome]}${h.manual ? "（手工修订，不加版本号）" : ""}` : h.jie === 1 ? "等价（零差核对）" : "—"}</td>
                    <td className="r k-mono">{d?.kernel_lines_changed !== undefined && d.kernel_lines_changed !== null ? `${d.kernel_lines_changed} 行` : h.jie === 1 ? "0 行" : "—"}</td>
                    <td className="r k-mono">{tasksAt(h.jie)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {doc.revisions.length > 0 && (
          <>
            <p className="t2">模块修订（不改版本号）：</p>
            <ul className="ev-rev" data-ev-revisions>{doc.revisions.map((r) => <li key={r.fire}><span className="k-mono">{r.fire}</span>{r.from ? <> ← <span className="k-mono">{r.from}</span></> : " 新增"}：<Plain text={plain(r.change)} /></li>)}</ul>
          </>
        )}
      </section>

      <div className="rd-grid">
        <HBars title="集成记录的结论" data="ev-outcomes" note={`已评审 ${t.decided} 份`} empty="还没有评审过的集成记录。"
          rows={t.decided === 0 ? [] : (Object.keys(OUTCOME_WORD) as EvoOutcome[]).map((k) => ({ key: k, label: OUTCOME_WORD[k], value: t[k], text: `${t[k]} 份`, title: OUTCOME_NOTE[k] }))} />
        <section className="ev-legend" aria-label="五种结论与两个记号">
          <h4>五种结论</h4>
          <dl>{(Object.keys(OUTCOME_WORD) as EvoOutcome[]).map((k) => <Fragment key={k}><dt>{OUTCOME_WORD[k]}</dt><dd>{OUTCOME_NOTE[k]}</dd></Fragment>)}</dl>
          <h4>两个记号</h4>
          <dl data-ev-marks>{(["unjudged", "failed"] as const).map((k) => <Fragment key={k}><dt><span className={`ev-mark ${GATE_WORD[k].tone}`}>原方案对照{GATE_WORD[k].word}</span></dt><dd>{GATE_WORD[k].note}</dd></Fragment>)}</dl>
        </section>
      </div>

      <section className="rd-sec">
        <h3>集成记录 <span className="t2">{STEPS.join(" → ")}；点方案名看结论、原方案对照、试火记录与读数</span></h3>
        {doc.dossiers.length === 0 ? <p className="muted">还没有集成记录。</p> : (
          <div className="rd-tbl">
            <table className="mini wide" data-ev-dossiers>
              <thead><tr><th>编号</th><th>方案</th><th>流程</th><th>状态</th><th>结论</th><th>评审</th><th className="r">内核改动</th></tr></thead>
              <tbody>{doc.dossiers.map((d) => <DossierRow key={d.dossier} d={d} />)}</tbody>
            </table>
          </div>
        )}
      </section>

      <section className="rd-sec">
        <h3>Holdout 对照 <span className="t2">任务按开始时锁定的版本分臂；差值是“采纳的方案 − 上一版”</span></h3>
        <p className="t2">告警门槛以集成记录预登记的读数为准；这里给的是两臂的通用读数，只作观察。系统不会自动回滚。</p>
        {doc.holdout.length === 0 ? <p className="muted">现在没有 Holdout 对照。</p> : doc.holdout.map((h) => <HoldoutCard key={`${h.slot}:${h.holdout}:${h.active}`} h={h} permille={cur.holdout_permille} />)}
      </section>

      <section className="rd-sec">
        <h3>各版本下开始的任务 <span className="t2">同一版本号下改过模块（修订）会有不止一个配置摘要</span></h3>
        <div className="rd-tbl">
          <table className="mini wide" data-ev-versions>
            <thead><tr><th>版本</th><th>配置摘要</th><th className="r">任务</th><th className="r">进行中</th><th className="r">做成率</th><th className="r">平均花费</th><th className="r">平均用时</th></tr></thead>
            <tbody>
              {doc.versions.map((v) => (
                <tr key={`${v.jie}:${v.digest ?? "-"}:${v.repinned ? 1 : 0}`} data-ev-digest={v.digest ?? "none"}>
                  <td className="k-mono">v{v.jie}{v.current ? <span className="t2"> · 当前</span> : null}{v.repinned ? <span className="t2"> · 人工改回</span> : null}</td>
                  <td className="k-mono" title={v.digest ?? undefined}>{v.digest ? short(v.digest) : "开始时没有记录（焚决之前）"}</td>
                  <td className="r k-mono">{v.tasks}</td><td className="r k-mono">{v.open}</td><td className="r k-mono">{pct(v.done_rate)}</td>
                  <td className="r k-mono">{money(v.avg_spent_usd_milli)}</td><td className="r k-mono">{mins(v.avg_wall_s)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
