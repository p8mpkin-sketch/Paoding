// 任务页“结构”的执行图：一张二维的图，先看骨架，再看细节。
// 会话是框，轮是框里的框，轮里的节点分三层：「组」（连续的几步，骨架看的就是它）、「段」（连续同类的几步，带计数）、
// 「步」（一次模型调用连同它发起的工具调用）；
// 一行排不下就换行；人的操作（指导、授权、追问、叫停）作为带颜色的节点插在它发生的位置上。
// 分组用的是与过程列表同一套规则（model/groups.ts），同一段在两处是同一个键、同一批成员。
// 布局是纯函数（model/execgraph.ts）；画布（缩放、拖拽、小地图）在 ExecCanvas.tsx，连同图库按需加载。
// 节点上只有种类与一句话；点节点，右侧滑出检视：这一步（或这一段）的每一条，与“过程”里是同一种行。
// 时间轴拨到哪一刻，图就是哪一刻的（数据本身就是那一刻的）。
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Maximize2, Minimize2, Minus, Plus, Scan, X } from "lucide-react";
import { defaultOpen, GROUP_MAX, layoutExec, levelOf, openAt, SKELETON_OVER } from "../model/execgraph";
import { dur } from "../model/trace";
import { btnClass } from "../kit";
import { usd } from "../model/text";
import type { ViewModel } from "../model/viewmodel";
import type { CanvasHandle } from "./ExecCanvas";
import { nodeText } from "./execnode";
import { kindWord, Row, type TraceData } from "./TaskTrace";
import { EvidenceDrawer } from "./TaskResult";
import { Plain } from "./registers";

// 画布连同图库单独成一块：第一次打开执行图才加载，别的页面不为它多下一个字节。
const ExecCanvas = lazy(() => import("./ExecCanvas"));

const NONE: ReadonlySet<string> = new Set();
const mmss = (ms: number) => { const s = Math.max(0, Math.floor(ms / 1000)); return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };

/** 检视抽屉的宽度（与 trace.css 的 .xg-insp 一致）。 */
const DRAWER = 420;
/**
 * 第一次打开时要不要直接铺满窗口：留在页内的话整张图要缩到这个倍数以下才放得进画布（字读不清），
 * 或者画布不到窗口高度的这个份额（页头、时间轴、输入条占掉太多），就铺满；Esc 或“退出全屏”回到页内。
 * 用户自己退出过，就记住留在页内（存在这台浏览器里），直到他再点“全屏”。
 */
export const AUTO_FULL_ZOOM = 0.8, AUTO_FULL_SHARE = 2 / 3;
const STAY_KEY = "paoding.exec_graph.stay_in_page";
const stays = (): boolean => { try { return localStorage.getItem(STAY_KEY) === "1"; } catch { return false; } };
const setStays = (v: boolean) => { try { if (v) localStorage.setItem(STAY_KEY, "1"); else localStorage.removeItem(STAY_KEY); } catch { /* 存不了就不记 */ } };

export function ExecGraph({ data, vm, seq, live, onLocate, focus }: {
  data: TraceData; vm: ViewModel; seq: number; live: boolean; onLocate: (key: string) => void;
  /** 从别处（过程、执行轨迹）定位过来：条目的 key，或段的键（"run:…"）。那个节点被带进视野并选中。 */
  focus?: string | null;
}) {
  const { trace, error, t0 } = data;
  const [sel, setSel] = useState<string | null>(null);
  const [follow, setFollow] = useState(true);
  const [touched, setTouched] = useState(false);
  const [full, setFull] = useState(false);
  const [aspect, setAspect] = useState(1.6);
  /** 用户自己展开或收起过：此后以这一份为准；没动过就按缺省（节点不多就显示细的一层，多了只显示骨架）。 */
  const [manual, setManual] = useState<ReadonlySet<string> | null>(null);
  const [rows, setRows] = useState<ReadonlySet<string>>(NONE);
  const [ev, setEv] = useState<string | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const canvas = useRef<CanvasHandle>(null);
  const pin = useRef<number | undefined>(undefined);
  /** 画布在页内的尺寸（与宽高比同时量）；第一次量到时决定要不要铺满。 */
  const [box, setBox] = useState({ w: 0, h: 0 });
  const decided = useRef(false);

  const base = useMemo(() => (trace ? layoutExec(trace, NONE, 1, 1) : null), [trace]);
  const open = useMemo(() => manual ?? (base ? defaultOpen(base) : NONE), [manual, base]);
  // 用户动过视角之后，每行排几个就钉住：图再长也只是往后接，不在眼前重排
  const g = useMemo(() => (trace ? layoutExec(trace, open, aspect, touched ? pin.current : undefined) : null), [trace, open, aspect, touched]);
  useEffect(() => { if (g) pin.current = g.perRow; }, [g]);

  const measure = useCallback(() => {
    const r = stage.current?.getBoundingClientRect();
    if (r && r.width > 0 && r.height > 0) { setAspect(r.width / r.height); setBox({ w: r.width, h: r.height }); }
  }, []);
  // 宽高比在这几个时刻量：第一次打开、进出全屏、点“适应窗口”，以及画布的尺寸变了而用户没动过视角时
  // （窗口拉大拉小、旁边的栏收起）。用户动过之后窗口再变也不重排：他正看着的地方不该自己挪走。
  const drawn = g !== null;
  useLayoutEffect(() => { measure(); }, [measure, full, drawn]);
  const touchedNow = useRef(touched);
  touchedNow.current = touched;
  useEffect(() => {
    const el = stage.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => { if (!touchedNow.current) measure(); });
    ro.observe(el);
    return () => ro.disconnect();
  }, [measure, drawn]);
  // 打开执行图的那一下把画布整个带进页面的可见范围：在画布上滚轮是平移图，不该还要先滚页面才看得全
  // （整栏贴着滚动区的底：标签条吸在顶上，工具栏与画布正好都在）
  useEffect(() => {
    if (!drawn) return;
    const pane = stage.current?.closest('[role="tabpanel"]');
    if (pane) pane.scrollIntoView?.({ block: "end" }); else stage.current?.scrollIntoView?.({ block: "nearest" });
  }, [drawn]);
  // 第一次量到画布：页内放不下一张读得清的图，就直接铺满
  useEffect(() => {
    if (decided.current || !g || box.w <= 0 || g.nodes.length === 0) return;
    decided.current = true;
    if (full || stays()) return;
    const zoom = Math.min(box.w / g.width, box.h / g.height);
    if (zoom < AUTO_FULL_ZOOM || box.h < window.innerHeight * AUTO_FULL_SHARE) setFull(true);
  }, [g, box, full]);
  // Esc 一次只关最上面的一层：证据抽屉、图例、检视抽屉，依次往下；没有别的可关了才退出铺满，也只有这时才记“留在页内”
  // （顺手按一下 Esc 关抽屉，不该把以后的缺省也改了）。
  const layers = useRef({ ev, sel, full });
  layers.current = { ev, sel, full };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const now = layers.current;
      const legend = root.current?.querySelector<HTMLDetailsElement>(".xg-legend[open]");
      if (now.ev !== null) setEv(null);
      else if (legend) legend.open = false;
      else if (now.sel !== null) setSel(null);
      else if (now.full) { setFull(false); setTouched(false); setStays(true); }
      else return;
      e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const onTouch = useCallback(() => { setTouched(true); setFollow(false); }, []);
  const toggleRun = useCallback((key: string) => {
    setManual((m) => { const next = new Set(m ?? open); if (next.has(key)) next.delete(key); else next.add(key); return next; });
    setSel(null);
  }, [open]);
  const select = useCallback((id: string | null) => setSel(id), []);

  // 从别处定位过来：找到装着那一条的节点（段收着就是那个段），选中它
  useEffect(() => {
    if (!focus || !g) return;
    const n = g.nodes.find((x) => x.id === focus || x.run === focus || x.group === focus || x.entries.some((e) => e.key === focus));
    if (n) setSel(n.id);
  }, [focus, drawn]); // eslint-disable-line react-hooks/exhaustive-deps

  const selNode = g?.nodes.find((n) => n.id === sel) ?? null;
  // 选中一步：它的各条都摊开；选中一段：先一行一条，点开才看全文
  useEffect(() => { setRows(selNode && selNode.type === "step" ? new Set(selNode.entries.map((x) => x.key)) : NONE); }, [sel]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!trace || !g || !base) return <p className="t2">{error ? <>读不到执行过程：<Plain text={error} /></> : "读取执行过程…"}</p>;
  if (g.nodes.length === 0 && g.boxes.length === 0) return <p className="t2" data-exec-empty>{live ? "正在起会话，第一步出来后图会从这里长出来。" : "这一刻还没有执行过程。"}</p>;

  const fit = () => { measure(); setTouched(false); canvas.current?.fit(); };
  const toggleFull = () => { setStays(full); setFull(!full); setTouched(false); };
  const level = levelOf(g, open);
  const setLevel = (l: "skeleton" | "steps" | "full") => { setManual(openAt(g, l)); setSel(null); };
  const groupsFolded = g.nodes.filter((n) => n.type === "group").length;
  const folded = g.nodes.filter((n) => n.type === "run").length;
  const group = selNode?.lease ? trace.sessions.find((s) => s.lease === selNode.lease) : undefined;
  const h = { onEvidence: setEv, pendingScope: new Set(vm.todo.filter((t) => t.why === "scope_request").map((t) => t.target)) };
  const selText = selNode ? nodeText(selNode) : null;
  const cost = selNode ? selNode.entries.reduce((a, x) => a + (x.cost?.usd_milli ?? 0), 0) : 0;

  return (
    <div ref={root} className={`xg${full ? " full" : ""}`} data-exec-graph data-full={full} data-touched={touched} data-inspect={selNode ? "node" : "none"} data-nodes={g.nodes.length} data-level={level ?? "mixed"} data-groups-folded={groupsFolded} data-runs-folded={folded}>
      <div className="xg-bar">
        {(g.groups.length > 0 || g.runs.length > 0) && (
          <div className="tr-seg" role="group" aria-label="详略">
            {/* 没有组的小图里，骨架就是“段收着”的那一层 */}
            <button type="button" aria-pressed={level === (g.groups.length > 0 ? "skeleton" : "steps")} data-action="xg-fold-all" title={`${g.skeletonCount} 个节点：连续的几步并成一组`} onClick={() => setLevel(g.groups.length > 0 ? "skeleton" : "steps")}>骨架</button>
            {g.groups.length > 0 && <button type="button" aria-pressed={level === "steps"} data-action="xg-open-steps" title={`${g.stepCount} 个节点：每一步一个节点，连续同类的并成一段`} onClick={() => setLevel("steps")}>展开到步</button>}
            {g.runs.length > 0 && <button type="button" aria-pressed={level === "full"} data-action="xg-open-all" title={`${g.fullCount} 个节点：每一步都摊开`} onClick={() => setLevel("full")}>全部展开</button>}
          </div>
        )}
        <div className="tr-seg" role="group" aria-label="缩放">
          <button type="button" aria-label="缩小" title="缩小" data-action="xg-zoom-out" onClick={() => { onTouch(); canvas.current?.zoom(-1); }}><Minus aria-hidden="true" /></button>
          <button type="button" aria-label="放大" title="放大" data-action="xg-zoom-in" onClick={() => { onTouch(); canvas.current?.zoom(1); }}><Plus aria-hidden="true" /></button>
          <button type="button" data-action="xg-fit" title="把整张图收进画布" onClick={fit}><Scan aria-hidden="true" />适应窗口</button>
        </div>
        <span className="t2 k-mono" data-exec-count>{g.nodes.length} 个节点 · {trace.sessions.length} 个会话{groupsFolded > 0 ? ` · ${groupsFolded} 组收着` : ""}{folded > 0 ? ` · ${folded} 段收着` : ""}</span>
        <span className="grow" />
        <details className="xg-legend">
          <summary>图例与操作</summary>
          <div className="xg-legend-b t2">
            <span><i className="lg" />一步：一次模型调用连同它发起的工具调用</span>
            <span><i className="lg grp" />一组：连续的几步（最多 {GROUP_MAX} 步），写的是这一组里第一条自述的首句，×N 是步数，点它展开</span>
            <span><i className="lg run" />一段：连续同类的几步，×N 是次数，点它展开</span>
            <span><i className="lg now" />在做</span><span><i className="lg bad" />出错</span><span><i className="lg warn" />输出被截断、到输出上限</span>
            <span><i className="lg you" />你的操作、等你批</span><span><i className="lg done" />交付</span>
            <span>节点下沿的细条是用时，越长越久。</span>
            <span>拖动平移；滚轮平移；按住 Ctrl 或 ⌘ 滚轮、双指捏合缩放。</span>
            <span>缺省显示节点数不超过 {SKELETON_OVER} 的最细一层：全部展开、展开到步、骨架。</span>
            <span>人的操作、在做、交付、判定总是单独一个节点，不并进组里。出错的步并在组里，组的右下角标“出错 N”，展开看是哪几步；只有一轮的最后一步出错（没有再接着做）才单独成点。</span>
          </div>
        </details>
        {live && <button type="button" className={`tr-follow${follow ? " on" : ""}`} aria-pressed={follow} data-action="xg-follow" onClick={() => setFollow((v) => !v)}><span className="tl-dot" aria-hidden="true" />跟到最新</button>}
        <button type="button" className="tr-follow" aria-pressed={full} data-action="xg-full" onClick={toggleFull}>{full ? <Minimize2 aria-hidden="true" /> : <Maximize2 aria-hidden="true" />}{full ? <>退出全屏<kbd className="xg-kbd">Esc</kbd></> : "全屏"}</button>
      </div>
      <div className="xg-stage" ref={stage}>
        <Suspense fallback={<p className="t2 xg-loading">正在准备画布…</p>}>
          <ExecCanvas ref={canvas} layout={g} trace={trace} sel={sel} live={live} follow={follow} inset={selNode ? DRAWER : 0} touched={touched} onTouch={onTouch} onSelect={select} onToggleRun={toggleRun} />
        </Suspense>
        {selNode && selText && (
          <aside className="xg-insp" aria-label="检视" data-exec-inspect>
            <div className="xg-insp-h">
              <h2 className="ws-h">{selNode.type === "group" ? "一组" : selText.kind}{selText.name && <span className="k-mono">{selText.name}</span>}{selNode.type === "run" && <span className="ct k-mono">连续 {selNode.calls.length} 次</span>}{selNode.type === "group" && <span className="ct k-mono">共 {selNode.steps} 步{selNode.fails > 0 ? ` · 出错 ${selNode.fails}` : ""}</span>}</h2>
              <button type="button" className="tr-chev" aria-label="关闭检视" data-action="xg-insp-close" onClick={() => setSel(null)}><X aria-hidden="true" /></button>
            </div>
            <p className="xg-meta t2">
              <span className="k-mono">{mmss(selNode.entries[0].at - t0)}</span>
              {selNode.lease && <span>{kindWord(group?.kind ?? "")}会话 <span className="k-mono">{selNode.lease}</span></span>}
              {selNode.round !== null && selNode.round > 0 && <span>第 {selNode.round} 轮</span>}
              {selNode.dur !== null && <span>用时 {dur(selNode.dur)}</span>}
              {cost > 0 && <span>花费 {usd(cost)}</span>}
            </p>
            {selNode.type === "group" && <p className="xg-lead-p">{selText.brief}{selText.sub && <span className="t2 k-mono"> {selText.sub}</span>}</p>}
            <ol className="tr-list-in xg-rows" data-exec-rows={selNode.entries.length}>
              {selNode.entries.map((x) => (
                <Row key={x.key} x={x} t0={t0} h={h} sel={false} open={rows.has(x.key)} onSel={() => {}}
                  onToggle={() => setRows((r) => { const next = new Set(r); if (next.has(x.key)) next.delete(x.key); else next.add(x.key); return next; })} />
              ))}
            </ol>
            <div className="xg-acts">
              <button type="button" className={btnClass("bare", "sm")} data-action="xg-locate" onClick={() => onLocate((selNode.calls[0] ?? selNode.entries[0]).key)}>在过程里定位</button>
              {selNode.type === "run" && <button type="button" className={btnClass("bare", "sm")} data-action="xg-insp-open-run" onClick={() => toggleRun(selNode.id)}>在图上展开这一段</button>}
              {selNode.type === "group" && <button type="button" className={btnClass("bare", "sm")} data-action="xg-insp-open-group" onClick={() => toggleRun(selNode.id)}>在图上展开这一组</button>}
            </div>
          </aside>
        )}
      </div>
      <EvidenceDrawer id={ev} seq={seq} onClose={() => setEv(null)} />
    </div>
  );
}
