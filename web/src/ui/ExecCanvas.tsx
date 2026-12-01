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
import { ChevronsDownUp, ChevronsUpDown, Scissors, TriangleAlert } from "lucide-react";
import { inView, liveNode, panInto, type XBox, type XLayout, type XNode, type XWire } from "../model/execgraph";
import { dur, type SessionGroup, type Trace } from "../model/trace";
import { usd } from "../model/text";
import { nodeExtra, nodeName, nodeText, STATE_WORD } from "./execnode";
import { kindWord } from "./TaskTrace";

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

export type CanvasHandle = { fit: () => void; zoom: (dir: 1 | -1) => void };
export type CanvasProps = {
  layout: XLayout; trace: Trace; sel: string | null; live: boolean; follow: boolean;
  /** 检视抽屉盖住了画布右边多少像素：把选中的节点带进视野时要让开它。 */
  inset: number;
  /** 用户自己拖过或缩放过。 */
  touched: boolean;
  onTouch: () => void;
  onSelect: (id: string | null) => void;
  onToggleRun: (key: string) => void;
};

type Ctx = { sel: string | null; maxDur: number; sessions: Map<string, SessionGroup>; onSelect: (id: string | null) => void; onToggleRun: (key: string) => void; hl: string | null; setHl: (key: string | null) => void };
const CanvasCtx = createContext<Ctx>({ sel: null, maxDur: 0, sessions: new Map(), onSelect: () => {}, onToggleRun: () => {}, hl: null, setHl: () => {} });

type LeafNode = Node<{ n: XNode }, "leaf">;
type BoxNode = Node<{ b: XBox }, "box">;
type WireNode = Node<{ wires: XWire[]; w: number; h: number }, "wires">;
type AnyNode = LeafNode | BoxNode | WireNode;

const Leaf = memo(function Leaf({ data }: NodeProps<LeafNode>) {
  const { n } = data;
  const { sel, maxDur, onSelect, onToggleRun, hl, setHl } = useContext(CanvasCtx);
  const t = nodeText(n);
  const on = sel === n.id;
  const extra = nodeExtra(n);
  const bar = n.dur !== null && maxDur > 0 ? Math.max(4, Math.round((n.dur / maxDur) * 100)) : 0;
  return (
    <div className={`xg-n ${n.type} st-${n.state}${on ? " sel" : ""}${n.run ? " in-run" : ""}${n.group ? " in-group" : ""}${n.group && n.group === hl ? " hl" : ""}`} data-node-box={n.id}>
      {/* 不另写 aria-label：按钮的名字就是框里的字（读屏与语音操作对得上），框里没有的补在看不见的一段里 */}
      <button type="button" className="xg-n-b" data-node={n.id} data-node-kind={n.type} data-node-state={n.state} data-node-flags={n.flags.join(" ") || undefined}
        data-node-name={nodeName(n)} aria-pressed={on} onClick={() => onSelect(on ? null : n.id)}>
        {n.type === "group" ? (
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
      {n.type === "run" && (
        <button type="button" className="xg-count k-mono" data-action="xg-run-open" data-run={n.id} aria-label={`展开这 ${n.calls.length} 次`} title="展开成一步一步" onClick={() => onToggleRun(n.id)}>
          ×{n.calls.length}<ChevronsUpDown aria-hidden="true" />
        </button>
      )}
      {n.type === "group" && n.fails > 0 && <span className="xg-fails k-mono" aria-hidden="true" data-node-fails={n.fails} title={`这一组里有 ${n.fails} 步出错，展开看是哪几步`}><TriangleAlert />出错 {n.fails}</span>}
      {n.type === "group" && (
        <button type="button" className="xg-count corner k-mono" data-action="xg-group-open" data-group={n.id} aria-label={`展开这 ${n.steps} 步`} title="展开成一步一步" onClick={() => onToggleRun(n.id)}>
          ×{n.steps}<ChevronsUpDown aria-hidden="true" />
        </button>
      )}
      {n.group && n.groupHead && (
        <button type="button" className="xg-count fold grp k-mono" data-action="xg-group-close" data-group={n.group} aria-label={`收起这 ${n.steps} 步`} title="收回成一组" onClick={() => { setHl(null); onToggleRun(n.group!); }}
          onMouseEnter={() => setHl(n.group)} onMouseLeave={() => setHl(null)} onFocus={() => setHl(n.group)} onBlur={() => setHl(null)}>
          <ChevronsDownUp aria-hidden="true" />{n.steps}
        </button>
      )}
      {n.run && n.runHead && (
        <button type="button" className={`xg-count fold k-mono${n.groupHead ? " shift" : ""}`} data-action="xg-run-close" data-run={n.run} aria-label={`收起这 ${n.runCalls} 次`} title="收回成一段" onClick={() => onToggleRun(n.run!)}>
          <ChevronsDownUp aria-hidden="true" />
        </button>
      )}
    </div>
  );
});

const Box = memo(function Box({ data }: NodeProps<BoxNode>) {
  const { b } = data;
  const { sessions } = useContext(CanvasCtx);
  const g = sessions.get(b.lease);
  if (b.type === "round") {
    if (!b.framed) return null;
    const r = g?.rounds.find((x) => x.n === b.round);
    return (
      <div className="xg-box round" data-box={b.id}>
        <span className="xg-box-h"><b>第 {b.round} 轮</b>{r && <span className="k-mono">模型调用 {r.turns} · 工具调用 {r.calls}{r.to > r.from ? ` · ${dur(r.to - r.from)}` : ""}</span>}</span>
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

const Inner = forwardRef<CanvasHandle, CanvasProps>(function Inner({ layout, trace, sel, live, follow, inset, touched, onTouch, onSelect, onToggleRun }, ref) {
  const rf = useReactFlow<AnyNode>();
  // 视口可以动了没有。不等“节点都量过了”：位置与尺寸全是布局给的，而且不画框线的轮框根本没有东西可量。
  const ready = rf.viewportInitialized;
  const wrap = useRef<HTMLDivElement>(null);
  const vp = useViewport();
  const nodes = useMemo(() => toNodes(layout), [layout]);
  const sessions = useMemo(() => new Map(trace.sessions.map((s) => [s.lease, s])), [trace]);
  const [hl, setHl] = useState<string | null>(null);
  const ctx = useMemo<Ctx>(() => ({ sel, maxDur: layout.maxDur, sessions, onSelect, onToggleRun, hl, setHl }), [sel, layout.maxDur, sessions, onSelect, onToggleRun, hl]);
  const now = live ? liveNode(layout) : null;

  const size = () => ({ w: wrap.current?.clientWidth ?? 0, h: wrap.current?.clientHeight ?? 0 });
  const viewOf = (v: Viewport) => { const s = size(); return { x: -v.x / v.zoom, y: -v.y / v.zoom, w: s.w / v.zoom, h: s.h / v.zoom }; };
  const panTo = useCallback((id: string, center: boolean, right = 0) => {
    const n = layout.nodes.find((x) => x.id === id);
    if (!n) return;
    const v = rf.getViewport();
    const s = { w: (wrap.current?.clientWidth ?? 0) - right, h: wrap.current?.clientHeight ?? 0 };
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

  useImperativeHandle(ref, () => ({
    fit: () => fit(180),
    zoom: (dir) => { void (dir > 0 ? rf.zoomIn({ duration: 120 }) : rf.zoomOut({ duration: 120 })); },
  }), [rf, fit]);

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
    if (ready && sel) panTo(sel, false, inset);
  }, [ready, sel, inset, box.w, box.h]); // eslint-disable-line react-hooks/exhaustive-deps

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
      <div className="xg-flow" ref={wrap} data-graph-canvas data-zoom={vp.zoom.toFixed(3)} data-vx={Math.round(vp.x)} data-vy={Math.round(vp.y)} data-per-row={layout.perRow}>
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
