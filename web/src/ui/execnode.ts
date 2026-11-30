// 执行图节点上的字（画布与检视共用；不引图库，所以不在按需加载的那一块里）。
import type { LucideIcon } from "lucide-react";
import type { ActSay, ActThink, ActTurn } from "../api/activity-types";
import type { XNode } from "../model/execgraph";
import { headline, programOf, sigParts } from "../model/groups";
import { commandOf, entryAtom, FLAG_WORD, isExec, STOP_WORD, tok } from "../model/trace";
import { usd } from "../model/text";
import { kindOf, labelOf } from "./TaskTrace";

export const STATE_WORD: Record<XNode["state"], string> = { now: "在做", bad: "出错", warn: "", you: "", need: "等你批", done: "", end: "", idle: "" };

/** 节点上的字：种类、名字、一句话。默认只有这些；token、用时、谁发起的在检视里。 */
export function nodeText(n: XNode): { Icon: LucideIcon; kind: string; name: string; brief: string; count: number } {
  const first = n.entries[0];
  if (n.calls.length > 0) {
    const c = n.calls[0];
    const { Icon, word } = kindOf(c);
    const cmd = commandOf(c) ?? "";
    const name = n.type === "run" && n.sig ? (sigParts(n.sig).program ?? sigParts(n.sig).tool) : isExec(c) ? programOf(cmd) : (c.tool ?? labelOf(c).label);
    return { Icon, kind: word, name, brief: headline(cmd, false, 120), count: n.calls.length };
  }
  if (entryAtom(first).role === "loose") {
    const { Icon, word } = kindOf(first);
    const l = labelOf(first);
    return { Icon, kind: word, name: "", brief: first.item || !first.ev ? l.sub : headline(first.text.replace(/^\S+\s/, ""), false, 120), count: 0 };
  }
  const say = n.entries.find((x) => x.kind === "say");
  if (say) { const { Icon, word } = kindOf(say); return { Icon, kind: word, name: "", brief: headline((say.item as ActSay).text, true, 120), count: 0 }; }
  const turn = n.entries.find((x) => x.kind === "turn" || x.kind === "cost");
  if (turn) {
    const { Icon } = kindOf(turn);
    const t = turn.item as ActTurn | undefined;
    return { Icon, kind: "模型调用", name: "", brief: t ? `${STOP_WORD[t.stop] ?? t.stop} · ${tok(t.in)}→${tok(t.out)}` : turn.cost ? usd(turn.cost.usd_milli) : "", count: 0 };
  }
  const { Icon, word } = kindOf(first);
  const th = first.item as ActThink | undefined;
  return { Icon, kind: word, name: "", brief: th && !th.redacted ? headline(th.text ?? "", true, 120) : "", count: 0 };
}

/** 框里看不见、但读屏要念的：标记的说法（图上只是个图标）与段的次数（图上在旁边的按钮里）。 */
export function nodeExtra(n: XNode): string {
  const t = nodeText(n);
  return [...n.flags.filter((f) => f !== "human" && f !== "failed").map((f) => FLAG_WORD[f]), n.type === "run" ? `连续 ${t.count} 次` : ""].filter(Boolean).join(" ");
}

/** 节点的名字（次序与框里的字一致）：测试与定位用。 */
export function nodeName(n: XNode): string {
  const t = nodeText(n);
  return [t.kind, t.name, t.count > 1 && n.type !== "run" ? `${t.count} 次` : "", STATE_WORD[n.state], t.brief, nodeExtra(n)].filter(Boolean).join(" ");
}
