// 执行图的画布：只管把布局函数（model/execgraph.ts）排好的图画出来，以及缩放、拖拽、适应窗口、小地图。
// 画布用 React Flow（@xyflow/react）；节点的位置全部由我们的布局给，不让它排、不让人拖节点。
// 这个文件连同图库单独成一块，第一次打开“结构”时才加载（ExecGraph.tsx 里按需引入）。
//
// 视角的规矩：
//   - 第一次打开自动适应窗口；用户没动过之前，图长了就重新收拢。
//   - 用户拖过或缩放过之后不再自动挪；只有“跟到最新”开着时，把在途的节点平移进视野（不缩放）。
//   - 普通滚轮平移；按住 Ctrl（苹果机是 ⌘）滚轮、触控板双指捏合才缩放——这张图嵌在会滚动的页面里，滚轮直接缩放容易误触。
import { createContext, forwardRef, memo, useCallback, useContext, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import { getViewportForBounds, MiniMap, ReactFlow, ReactFlowProvider, useReactFlow, useViewport, type Node, type NodeProps, type Viewport } from "@xyflow/react";
import "@xyflow/react/dist/base.css";
import { ChevronDown, ChevronsDownUp, ChevronsUpDown, ChevronUp, Layers, Scissors, TriangleAlert } from "lucide-react";
import { detailKey, detailRows, foldKey, inView, liveNode, panInto, stepTo, type XBox, type XLayout, type XNode, type XWire } from "../model/execgraph";
import { headline } from "../model/groups";
import { commandOf, dur, isExec, type Entry, type SessionGroup, type Trace } from "../model/trace";
import { usd } from "../model/text";
import { nodeExtra, nodeName, nodeText, STATE_WORD } from "./execnode";
import { kindOf, kindWord, labelOf } from "./TaskTrace";

/** 节点超过这个数、并且整张图没有全在视野里，才显示小地图。 */
export const MINIMAP_OVER = 12;
/** 节点超过这个数只渲染视野里的（少的时候全画，省掉它的开销）。 */
const CULL_OVER = 300;
/** 边上那个“去看在做的那一步”的标的宽度（与 trace.css 的 .xg-away 一致）。 */
const AWAY_W = 148;
/** 小地图连同外边距占的那一块：画出来之后按实际量，这是它还没画出来那一帧用的估计。 */
const MAP_W = 270;
const MAP_H = 194;
const MIN_ZOOM = 0.08, MAX_ZOOM = 1.6;
/** 适应窗口：图比画布小的时候最多放大到这个倍数（再大字就比页面上别处大出一截了），四周留一点边。 */
const FIT_MAX = 1.25, FIT_PAD = 0.02;

export type CanvasHandle = { fit: () => void; zoom: (dir: 1 | -1) => void; /** 把一个节点带到画布中间，并把键盘焦点放上去。 */ reveal: (id: string) => void };
export type CanvasProps = {
  layout: XLayout; trace: Trace; sel: string | null; live: boolean; follow: boolean;
  /** 检视抽屉盖住了画布右边（宽屏）或下边（手机）多少像素：把选中的节点带进视野时要让开它。 */
  inset: { right: number; bottom: number };
  /** 筛选或搜索命中的节点；没在筛选为 null。命中的照常，其余变淡。 */
  hits: ReadonlySet<string> | null;
  /** 键盘上按了 0：适应窗口（外壳要顺带把“动过”清掉）。 */
  onFit: () => void;
  /** 用户自己拖过或缩放过。 */
  touched: boolean;
  onTouch: () => void;
  onSelect: (id: string | null) => void;
  onToggleRun: (key: string) => void;
};

type Ctx = {
  sel: string | null; maxDur: number; sessions: Map<string, SessionGroup>; onSelect: (id: string | null) => void; onToggleRun: (key: string) => void;
  hl: string | null; setHl: (key: string | null) => void;
  hits: ReadonlySet<string> | null;
  /** Tab 进画布时落在哪个节点上（别的节点用方向键走到）。 */
  tab: string | null; setTab: (id: string) => void;
};
const CanvasCtx = createContext<Ctx>({ sel: null, maxDur: 0, sessions: new Map(), onSelect: () => {}, onToggleRun: () => {}, hl: null, setHl: () => {}, hits: null, tab: null, setTab: () => {} });

/** 收起的框那个节点上的字：轮写第几轮，会话写种类与编号；第二行是合计。 */
function foldText(n: XNode, g: SessionGroup | undefined): { title: string; sum: string } {
  if (n.round !== null) {
    const r = g?.rounds.find((x) => x.n === n.round);
    return { title: `第 ${n.round} 轮`, sum: r ? `模型调用 ${r.turns} · 工具调用 ${r.calls}` : "" };
  }
  return { title: `${kindWord(g?.kind ?? "")}会话 ${n.lease ?? ""}`, sum: g ? `模型 ${g.turns} · 工具 ${g.calls}${g.failed ? ` · 失败 ${g.failed}` : ""}` : "" };
}

/** 展开的一步里的一行：一个工具调用或一个登记的文件。 */
function DetailRow({ x }: { x: Entry }) {
  const { Icon } = kindOf(x);
  // 命令只写命令本身（开头就是程序名）；别的工具写工具名与它的要点；文件写登记号
  const exec = isExec(x);
  const name = x.kind === "file" ? labelOf(x).label : exec ? "" : (x.tool ?? "工具");
  const text = exec ? headline(commandOf(x) ?? "", false, 80) : labelOf(x).sub;
  const st = x.state === "now" ? "在做" : x.state === "bad" ? "出错" : x.state === "gone" ? "没等到结果" : "";
  return (
    <li className={`xg-row${x.state === "now" ? " now" : x.state === "bad" || x.state === "gone" ? " bad" : ""}${x.kind === "file" ? " file" : ""}`} data-detail-row={x.key}>
      <Icon aria-hidden="true" />{name && <b className="k-mono">{name}</b>}<span className="k-mono">{text}</span>{st && <em>{st}</em>}
    </li>
  );
}

type LeafNode = Node<{ n: XNode }, "leaf">;
type BoxNode = Node<{ b: XBox }, "box">;
type WireNode = Node<{ wires: XWire[]; w: number; h: number }, "wires">;
type AnyNode = LeafNode | BoxNode | WireNode;

const Leaf = memo(function Leaf({ data }: NodeProps<LeafNode>) {
  const { n } = data;
  const { sel, maxDur, sessions, onSelect, onToggleRun, hl, setHl, hits, tab, setTab } = useContext(CanvasCtx);
  const t = nodeText(n);
  const fold = n.type === "fold" ? foldText(n, sessions.get(n.lease ?? "")) : null;
  const rows = n.detail ? detailRows(n) : [];
  const on = sel === n.id;
  const extra = nodeExtra(n);
  const bar = n.dur !== null && maxDur > 0 ? Math.max(4, Math.round((n.dur / maxDur) * 100)) : 0;
  return (
    <div className={`xg-n ${n.type} st-${n.state}${on ? " sel" : ""}${n.run ? " in-run" : ""}${n.group ? " in-group" : ""}${n.group && n.group === hl ? " hl" : ""}${n.detail ? " detail" : ""}${hits ? (hits.has(n.id) ? " hit" : " dim") : ""}`} data-node-box={n.id} data-hit={hits ? hits.has(n.id) : undefined}>
      {/* 不另写 aria-label：按钮的名字就是框里的字（读屏与语音操作对得上），框里没有的补在看不见的一段里 */}
      <button type="button" className="xg-n-b" data-node={n.id} data-node-kind={n.type} data-node-state={n.state} data-node-flags={n.flags.join(" ") || undefined}
        data-node-name={fold ? `${fold.title} ${fold.sum} 收着${n.fails > 0 ? `，其中 ${n.fails} 处出错` : ""}` : nodeName(n)} aria-pressed={on} tabIndex={tab === n.id ? 0 : -1} onFocus={() => setTab(n.id)} onClick={() => onSelect(on ? null : n.id)}>
        {fold ? (
          <>
            <span className="xg-n-1"><Layers aria-hidden="true" /><b>{fold.title}</b>{" "}<span className="xg-marks">{STATE_WORD[n.state] && <span className="xg-st">{STATE_WORD[n.state]}</span>}</span>{" "}</span>
            <span className="xg-n-2 k-mono">{fold.sum || " "}</span>
            <span className="sr-only"> 收着{n.fails > 0 ? `，其中 ${n.fails} 处出错` : ""}</span>
          </>
        ) : n.type === "group" ? (
          <>
            <span className="xg-lead" title={t.sub}><t.Icon aria-hidden="true" /><b>{t.brief || " "}</b>{" "}</span>
            {t.sub && <span className="sr-only">{t.sub} </span>}
          </>
        ) : (
          <>
            <span className="xg-n-1">
              <t.Icon aria-hidden="true" />
              <span className="xg-k">{t.kind}</span>{" "}
              {t.name && <><b className="k-mono">{t.name}</b>{" "}</>}
              {t.count > 1 && n.type !== "run" && <><span className="xg-more k-mono">{t.count} 次</span>{" "}</>}
              <span className="xg-marks">
                {n.flags.includes("truncated") && <Scissors aria-hidden="true" />}
                {(n.flags.includes("cut") || n.flags.includes("refused") || n.flags.includes("abnormal")) && <TriangleAlert aria-hidden="true" />}
                {STATE_WORD[n.state] && <span className="xg-st">{STATE_WORD[n.state]}</span>}
              </span>{" "}
            </span>
            <span className="xg-n-2 k-mono">{t.brief || " "}</span>
          </>
        )}
        {extra && <span className="sr-only"> {extra}</span>}
        {bar > 0 && <span className="xg-dur" aria-hidden="true" style={{ width: `${bar}%` }} />}
        {n.state === "now" && <span className="xg-pulse" aria-hidden="true" />}
      </button>
      {rows.length > 0 && <ul className="xg-rows-in" data-detail={n.id} aria-label="这一步发起的调用">{rows.map((x) => <DetailRow key={x.key} x={x} />)}</ul>}
      {n.expandable && (
        <button type="button" className="xg-more-b" tabIndex={-1} data-action={n.detail ? "xg-step-close" : "xg-step-open"} data-step={n.id} aria-expanded={n.detail}
          aria-label={n.detail ? "收起这一步的调用" : "展开这一步的调用"} title={n.detail ? "收起" : "展开成一小列：它发起的工具调用与登记的文件"} onClick={() => onToggleRun(detailKey(n.id))}>
          {n.detail ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
        </button>
      )}
      {n.fold && (
        <button type="button" className="xg-count corner k-mono" tabIndex={-1} data-action="xg-box-open" data-fold={n.fold} aria-label={`展开${fold?.title ?? ""}`} title="展开这个框" onClick={() => onToggleRun(foldKey(n.fold!))}>
          <ChevronsUpDown aria-hidden="true" />
        </button>
      )}
      {n.type === "run" && (
        <button type="button" className="xg-count k-mono" tabIndex={-1} data-action="xg-run-open" data-run={n.id} aria-label={`展开这 ${n.calls.length} 次`} title="展开成一步一步" onClick={() => onToggleRun(n.id)}>
          ×{n.calls.length}<ChevronsUpDown aria-hidden="true" />
        </button>
      )}
      {n.fails > 0 && <span className="xg-fails k-mono" aria-hidden="true" data-node-fails={n.fails} title={`里面有 ${n.fails} 处出错，展开看是哪几步`}><TriangleAlert />出错 {n.fails}</span>}
      {n.type === "group" && (
        <button type="button" className="xg-count corner k-mono" tabIndex={-1} data-action="xg-group-open" data-group={n.id} aria-label={`展开这 ${n.steps} 步`} title="展开成一步一步" onClick={() => onToggleRun(n.id)}>
          ×{n.steps}<ChevronsUpDown aria-hidden="true" />
        </button>
      )}
      {n.group && n.groupHead && (
        <button type="button" className="xg-count fold grp k-mono" tabIndex={-1} data-action="xg-group-close" data-group={n.group} aria-label={`收起这 ${n.steps} 步`} title="收回成一组" onClick={() => { setHl(null); onToggleRun(n.group!); }}
          onMouseEnter={() => setHl(n.group)} onMouseLeave={() => setHl(null)} onFocus={() => setHl(n.group)} onBlur={() => setHl(null)}>
          <ChevronsDownUp aria-hidden="true" />{n.steps}
        </button>
      )}
      {n.run && n.runHead && (
        <button type="button" className={`xg-count fold k-mono${n.groupHead ? " shift" : ""}`} tabIndex={-1} data-action="xg-run-close" data-run={n.run} aria-label={`收起这 ${n.runCalls} 次`} title="收回成一段" onClick={() => onToggleRun(n.run!)}>
          <ChevronsDownUp aria-hidden="true" />
        </button>
      )}
    </div>
  );
});

const Box = memo(function Box({ data }: NodeProps<BoxNode>) {
  const { b } = data;
  const { sessions, onToggleRun } = useContext(CanvasCtx);
  const g = sessions.get(b.lease);
  if (b.type === "round") {
    if (!b.framed) return null;
    const r = g?.rounds.find((x) => x.n === b.round);
    return (
      <div className="xg-box round" data-box={b.id}>
        <span className="xg-box-h"><b>第 {b.round} 轮</b>{r && <span className="k-mono">模型调用 {r.turns} · 工具调用 {r.calls}{r.to > r.from ? ` · ${dur(r.to - r.from)}` : ""}</span>}
          <button type="button" className="xg-box-fold" tabIndex={-1} data-action="xg-box-fold" data-fold={b.id} aria-label={`收起第 ${b.round} 轮`} title="收成一个节点" onClick={() => onToggleRun(foldKey(b.id))}><ChevronsDownUp aria-hidden="true" /></button>
        </span>
      </div>
    );
  }
  return (
    <div className={`xg-box session${g?.active ? " on" : ""}`} data-box={b.id} data-lane={b.lease}>
      <span className="xg-box-h">
        <span className={`pulse${g?.active ? "" : " off"}`} aria-hidden="true" />
        <b>{kindWord(g?.kind ?? "")}会话</b>
        <span className="k-mono ink3">{b.lease}</span>
        {g?.model && <span className="k-mono">{g.model}</span>}
        <span>{g?.active ? "在做" : g?.outcome ? `结束（${g.outcome}）` : "已结束"}</span>
        {g?.after && <span>接力自 <span className="k-mono">{g.after}</span></span>}
        {g && <span className="k-mono xg-box-sum">模型 {g.turns} · 工具 {g.calls}{g.failed ? ` · 失败 ${g.failed}` : ""}{g.usd_milli ? ` · ${usd(g.usd_milli)}` : ""}</span>}
        <button type="button" className="xg-box-fold" tabIndex={-1} data-action="xg-box-fold" data-fold={b.id} aria-label={`收起${kindWord(g?.kind ?? "")}会话 ${b.lease}`} title="收成一个节点" onClick={() => onToggleRun(foldKey(b.id))}><ChevronsDownUp aria-hidden="true" /></button>
      </span>
    </div>
  );
});

const Wires = memo(function Wires({ data }: NodeProps<WireNode>) {
  return (
    <svg className="xg-wires" width={data.w} height={data.h} viewBox={`0 0 ${data.w} ${data.h}`} aria-hidden="true" focusable="false">
      <defs>
        <marker id="xg-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L8,4 L0,8 z" className="xg-arrowhead" /></marker>
      </defs>
      {data.wires.map((w) => <path key={w.id} className={`xg-e ${w.kind}`} d={w.d} markerEnd="url(#xg-arrow)" />)}
    </svg>
  );
});

const NODE_TYPES = { leaf: Leaf, box: Box, wires: Wires };
const PRO = { hideAttribution: true };

function toNodes(g: XLayout): AnyNode[] {
  const inert = { draggable: false, selectable: false, focusable: false, connectable: false, deletable: false };
  const boxes: AnyNode[] = g.boxes.map((b) => ({ id: b.id, type: "box", position: { x: b.x, y: b.y }, width: b.w, height: b.h, zIndex: b.type === "session" ? 0 : 1, data: { b }, className: "xg-inert", ...inert }));
  const wires: AnyNode = { id: "wires", type: "wires", position: { x: 0, y: 0 }, width: g.width, height: g.height, zIndex: 2, data: { wires: g.wires, w: g.width, h: g.height }, className: "xg-inert", ...inert };
  const leaves: AnyNode[] = g.nodes.map((n) => ({ id: n.id, type: "leaf", position: { x: n.x, y: n.y }, width: n.w, height: n.h, zIndex: 3, data: { n }, ...inert }));
  return [...boxes, wires, ...leaves];
}

const miniColor = (n: AnyNode): string => {
  if (n.type === "wires") return "transparent";
  if (n.type === "box") return n.data.b.type === "session" ? "var(--xg-mini-box)" : "transparent";
  const s = n.data.n.fails > 0 ? "bad" : n.data.n.state;
  return s === "now" ? "var(--dai)" : s === "bad" ? "var(--zhe)" : s === "you" || s === "need" ? "var(--zhu)" : s === "done" || s === "end" ? "var(--qing)" : "var(--xg-mini-node)";
};

const Inner = forwardRef<CanvasHandle, CanvasProps>(function Inner({ layout, trace, sel, live, follow, inset, hits, touched, onTouch, onSelect, onToggleRun, onFit }, ref) {
  const rf = useReactFlow<AnyNode>();
  // 视口可以动了没有。不等“节点都量过了”：位置与尺寸全是布局给的，而且不画框线的轮框根本没有东西可量。
  const ready = rf.viewportInitialized;
  const wrap = useRef<HTMLDivElement>(null);
  const vp = useViewport();
  const nodes = useMemo(() => toNodes(layout), [layout]);
  const sessions = useMemo(() => new Map(trace.sessions.map((s) => [s.lease, s])), [trace]);
  const [hl, setHl] = useState<string | null>(null);
  const [tabAt, setTab] = useState<string | null>(null);
  // Tab 进画布落在：上次停的那个节点（还在的话）、选中的节点、否则第一个
  const tab = (tabAt && layout.nodes.some((n) => n.id === tabAt) ? tabAt : null) ?? (sel && layout.nodes.some((n) => n.id === sel) ? sel : null) ?? layout.nodes[0]?.id ?? null;
  const ctx = useMemo<Ctx>(() => ({ sel, maxDur: layout.maxDur, sessions, onSelect, onToggleRun, hl, setHl, hits, tab, setTab }), [sel, layout.maxDur, sessions, onSelect, onToggleRun, hl, hits, tab]);
  const now = live ? liveNode(layout) : null;

  const size = () => ({ w: wrap.current?.clientWidth ?? 0, h: wrap.current?.clientHeight ?? 0 });
  const viewOf = (v: Viewport) => { const s = size(); return { x: -v.x / v.zoom, y: -v.y / v.zoom, w: s.w / v.zoom, h: s.h / v.zoom }; };
  const panTo = useCallback((id: string, center: boolean, right = 0, bottom = 0) => {
    const n = layout.nodes.find((x) => x.id === id);
    if (!n) return;
    const v = rf.getViewport();
    const s = { w: (wrap.current?.clientWidth ?? 0) - right, h: (wrap.current?.clientHeight ?? 0) - bottom };
    if (s.w <= 0 || s.h <= 0) return;
    const view = { x: -v.x / v.zoom, y: -v.y / v.zoom, w: s.w / v.zoom, h: s.h / v.zoom };
    const d = center ? { dx: n.x + n.w / 2 - (view.x + view.w / 2), dy: n.y + n.h / 2 - (view.y + view.h / 2) } : panInto(view, n);
    if (d.dx || d.dy) void rf.setViewport({ x: v.x - d.dx * v.zoom, y: v.y - d.dy * v.zoom, zoom: v.zoom }, { duration: 180 });
  }, [layout, rf]);

  // 画布自己的尺寸：变了（进出全屏、窗口拉大拉小、旁边的栏收起）而用户没动过视角，就重新适应——
  // 只看图的宽高变没变是不够的：窗口变了、每行排几个没变时，图还是那张图，视口却该重算。
  const [box, setBox] = useState({ w: 0, h: 0 });
  useEffect(() => {
    const el = wrap.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => setBox((b) => (b.w === el.clientWidth && b.h === el.clientHeight ? b : { w: el.clientWidth, h: el.clientHeight })));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // 适应窗口：整张图的外框是布局给的，视口自己算——不等图库量完节点，图一变就能立刻收拢
  const fit = useCallback((duration = 0) => {
    const w = wrap.current?.clientWidth ?? 0, h = wrap.current?.clientHeight ?? 0;
    if (w <= 0 || h <= 0 || layout.width <= 0 || layout.height <= 0) return;
    void rf.setViewport(getViewportForBounds({ x: 0, y: 0, width: layout.width, height: layout.height }, w, h, MIN_ZOOM, FIT_MAX, FIT_PAD), duration ? { duration } : undefined);
  }, [layout.width, layout.height, rf, box.w, box.h]); // eslint-disable-line react-hooks/exhaustive-deps

  const focusNode = useCallback((id: string) => {
    setTab(id);
    // 节点多时图库只画视野里的：先平移过去，等它画出来再把焦点放上去
    const go = (tries: number) => {
      const el = [...(wrap.current?.querySelectorAll<HTMLElement>("[data-node]") ?? [])].find((e) => e.dataset.node === id);
      if (el) el.focus({ preventScroll: true });
      else if (tries > 0) setTimeout(() => go(tries - 1), 60);
    };
    go(5);
  }, []);

  useImperativeHandle(ref, () => ({
    fit: () => fit(180),
    zoom: (dir) => { void (dir > 0 ? rf.zoomIn({ duration: 120 }) : rf.zoomOut({ duration: 120 })); },
    reveal: (id) => { panTo(id, true, inset.right, inset.bottom); focusNode(id); },
  }), [rf, fit, panTo, focusNode, inset.right, inset.bottom]);

  // 键盘：焦点在节点上时，方向键在节点间移动（Home、End 到头尾）；加减号缩放，0 适应窗口。回车、空格是按钮自己的：打开检视。
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const el = e.target as HTMLElement;
    if (!el.closest?.("[data-node], .xg-count, .xg-more-b, .xg-box-fold") && el !== wrap.current) return;
    if (e.key === "+" || e.key === "=") { e.preventDefault(); onTouch(); void rf.zoomIn({ duration: 120 }); return; }
    if (e.key === "-" || e.key === "_") { e.preventDefault(); onTouch(); void rf.zoomOut({ duration: 120 }); return; }
    if (e.key === "0") { e.preventDefault(); onFit(); return; }
    const from = el.closest<HTMLElement>("[data-node]")?.dataset.node;
    if (!from || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const to = stepTo(layout.nodes, from, e.key as Parameters<typeof stepTo>[2]);
    if (!to || to === from) return;
    panTo(to, false, inset.right, inset.bottom);
    focusNode(to);
  };

  // 没动过：图一变（长了、展开了、换了宽高比）就重新收拢。动过：不挪。
  useEffect(() => {
    if (ready && !touched) fit();
  }, [ready, touched, fit]);

  // 跟到最新：动过之后只把在途的节点平移进视野，不缩放
  const nowKey = now ? `${now.id}@${now.x},${now.y}` : "";
  useEffect(() => {
    if (ready && touched && follow && now) panTo(now.id, false);
  }, [ready, touched, follow, nowKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // 选中一个节点（点它，或从别处定位过来）：抽屉会盖住右边一截，被盖住或不在视野里就把它平移出来
  useEffect(() => {
    if (ready && sel) panTo(sel, false, inset.right, inset.bottom);
  }, [ready, sel, inset.right, inset.bottom, box.w, box.h]); // eslint-disable-line react-hooks/exhaustive-deps

  // 检视关了：为了让开抽屉平移过的图回到正中（用户没动过视角的话）
  useEffect(() => {
    if (ready && !touched && !sel) fit(180);
  }, [sel]); // eslint-disable-line react-hooks/exhaustive-deps

  const s = size();
  // 整张图都在视野里就不用小地图；看不全（放大了、图大）才显示
  const whole = s.w > 0 && inView(viewOf(vp), { x: 24, y: 24, w: Math.max(0, layout.width - 48), h: Math.max(0, layout.height - 48) });
  const away = now && s.w > 0 && !inView(viewOf(vp), now) ? now : null;
  const showMap = layout.nodes.length > MINIMAP_OVER && !whole;
  const edge = away ? (() => {
    const left = Math.min(Math.max((away.x + away.w / 2) * vp.zoom + vp.x, AWAY_W / 2 + 8), Math.max(AWAY_W / 2 + 8, s.w - AWAY_W / 2 - 8));
    const top = Math.min(Math.max((away.y + away.h / 2) * vp.zoom + vp.y, 22), s.h - 22);
    // 小地图占着左下角：标落进那一块就抬到它上面，两样不叠
    const el = showMap ? wrap.current : null, m = el?.querySelector(".react-flow__minimap")?.getBoundingClientRect(), o = el?.getBoundingClientRect();
    const mapW = m && o ? m.right - o.left + 8 : MAP_W, mapH = m && o ? o.bottom - m.top + 8 : MAP_H;
    const onMap = showMap && left - AWAY_W / 2 < mapW && top + 14 > s.h - mapH;
    return { left, top: onMap ? Math.max(22, s.h - mapH - 14) : top };
  })() : null;

  return (
    <CanvasCtx.Provider value={ctx}>
      <div className="xg-flow" ref={wrap} onKeyDown={onKeyDown} data-graph-canvas data-zoom={vp.zoom.toFixed(3)} data-vx={Math.round(vp.x)} data-vy={Math.round(vp.y)} data-per-row={layout.perRow}>
        <ReactFlow<AnyNode>
          nodes={nodes} edges={[]} nodeTypes={NODE_TYPES} proOptions={PRO}
          minZoom={MIN_ZOOM} maxZoom={MAX_ZOOM}
          panOnScroll zoomOnScroll={false} zoomOnPinch zoomOnDoubleClick={false} panOnDrag
          nodesDraggable={false} nodesConnectable={false} nodesFocusable={false} edgesFocusable={false} elementsSelectable={false}
          disableKeyboardA11y deleteKeyCode={null} selectionKeyCode={null} multiSelectionKeyCode={null}
          onlyRenderVisibleElements={layout.nodes.length > CULL_OVER}
          onMoveStart={(e) => { if (e) onTouch(); }}
          onPaneClick={() => onSelect(null)}
          aria-label="执行图"
        >
          {showMap && <MiniMap<AnyNode> pannable zoomable position="bottom-left" nodeColor={miniColor} nodeStrokeWidth={0} nodeBorderRadius={6} ariaLabel="小地图" bgColor="var(--paper-2)" maskColor="var(--xg-mini-mask)" />}
        </ReactFlow>
        {edge && away && (
          <button type="button" className="xg-away" style={edge} data-action="xg-goto-live" onClick={() => panTo(away.id, true)}>
            <span className="tl-dot" aria-hidden="true" />去看在做的那一步
          </button>
        )}
      </div>
    </CanvasCtx.Provider>
  );
});

/** 画布。外面要给它一个有高度的容器。 */
const ExecCanvas = forwardRef<CanvasHandle, CanvasProps>(function ExecCanvas(props, ref) {
  return <ReactFlowProvider><Inner {...props} ref={ref} /></ReactFlowProvider>;
});
export default ExecCanvas;
