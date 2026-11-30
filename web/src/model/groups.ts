// 条目的分组规则：过程列表、会话活动面板与执行图共用这一套（纯函数，不依赖界面，也不依赖条目的具体类型）。
//
// 两层：
//   第一层「步」——一次模型调用连同它带出来的东西。条目分四种角色：
//     head  头：思考、模型调用（turn）、端点代理的计量（cost）；
//     say   身：自述；
//     call  身：工具调用；
//     loose 其余一切（人的操作、授权、交付、判定、会话起止、轮末、文件……）。
//   头连着头攒在一起，等到第一个身出现；出现过身之后再来一个头，就是新的一步。loose 自己成一步，并打断前后。
//   只有事件账、没有会话活动的会话（严格道）分不出哪次模型调用发起了哪次执行：那样的调用标 alone，一次一步。
//   （不按“turn 开头”切：回放与假后端里思考排在 turn 前面，真 CLI 流又可能一个内容块一条 assistant 消息。）
//   第二层「连续同类」——相邻的步若都可并且签名相同，调用次数合计不少于 MIN_RUN，就并成一组，带计数。
//   可并的步：至少有一次调用；没有自述；头与调用都“平常”（plain：调用成功且输出没被截断，模型调用没停在上限或拒答）；
//   各次调用的签名相同。出错的、在途的、没等到结果的调用因此永远单独成条，一眼看得见。
//
// 保证（tests/groups.test.ts 的性质测试）：各步、各组的条目按序接起来，与输入逐条相同——不丢、不重、不换序。

export type Role = "head" | "say" | "call" | "loose";
/** 一个条目在分组里的样子。sig 只对调用有意义；plain 为假的条目所在的步不可并。
 *  alone：不知道是哪次模型调用发起的身（事件账里的执行留档，没有会话活动可对）——不与前面的身合成一步，自己另起。 */
export type Atom = { role: Role; sig?: string; plain: boolean; alone?: boolean };

export type Step<T> = {
  /** 这一步的全部条目，原次序。 */
  items: T[];
  head: T[]; says: T[]; calls: T[];
  /** 单独成步的条目（非头非身）。 */
  loose: boolean;
  /** 可并时的签名；不可并为 null。 */
  sig: string | null;
};
export type Run<T> = { sig: string; steps: Step<T>[]; items: T[]; calls: T[] };
export type Unit<T> = { type: "step"; step: Step<T> } | { type: "run"; run: Run<T> };

/** 连续同类至少这么多次调用才并成一组。 */
export const MIN_RUN = 3;

/** 第一层：把一串按次序的条目切成步。 */
export function stepsOf<T>(items: readonly T[], atom: (x: T) => Atom): Step<T>[] {
  const out: Step<T>[] = [];
  let cur: Step<T> | null = null;
  let body = false;
  let sealed = false;
  let ok = true;
  let sigs: string[] = [];
  const flush = () => {
    if (!cur) return;
    const same = sigs.length > 0 && sigs.every((s) => s !== "" && s === sigs[0]);
    cur.sig = ok && same && cur.says.length === 0 ? sigs[0] : null;
    out.push(cur);
    cur = null; body = false; sealed = false; ok = true; sigs = [];
  };
  for (const x of items) {
    const a = atom(x);
    if (a.role === "loose") {
      flush();
      out.push({ items: [x], head: [], says: [], calls: [], loose: true, sig: null });
      continue;
    }
    if (sealed || (body && (a.role === "head" || a.alone))) flush();
    if (a.alone) sealed = true;
    cur ??= { items: [], head: [], says: [], calls: [], loose: false, sig: null };
    cur.items.push(x);
    if (!a.plain) ok = false;
    if (a.role === "head") cur.head.push(x);
    else {
      body = true;
      if (a.role === "say") cur.says.push(x);
      else { cur.calls.push(x); sigs.push(a.sig ?? ""); }
    }
  }
  flush();
  return out;
}

/** 第二层：相邻、可并、同签名的步并成组；不够 min 次调用的照旧一步一步给。 */
export function unitsOf<T>(steps: readonly Step<T>[], min: number = MIN_RUN): Unit<T>[] {
  const out: Unit<T>[] = [];
  let i = 0;
  while (i < steps.length) {
    const s = steps[i];
    if (s.sig === null) { out.push({ type: "step", step: s }); i++; continue; }
    let j = i + 1;
    while (j < steps.length && steps[j].sig === s.sig) j++;
    const part = steps.slice(i, j);
    const calls = part.flatMap((p) => p.calls);
    if (calls.length >= Math.max(2, min)) out.push({ type: "run", run: { sig: s.sig, steps: part, items: part.flatMap((p) => p.items), calls } });
    else for (const p of part) out.push({ type: "step", step: p });
    i = j;
  }
  return out;
}

/** 两层合起来。 */
export function group<T>(items: readonly T[], atom: (x: T) => Atom, min: number = MIN_RUN): Unit<T>[] {
  return unitsOf(stepsOf(items, atom), min);
}

/** 一个单元的全部条目，原次序。 */
export function itemsOf<T>(u: Unit<T>): T[] {
  return u.type === "run" ? u.run.items : u.step.items;
}

/** 命令的程序名：跳过前面的环境变量赋值与 sudo/env/time，取第一个词的文件名部分。只用来判“同类”，不解释命令。 */
export function programOf(command: string): string {
  const words = command.trim().split(/\s+/);
  let i = 0;
  while (i < words.length - 1 && (/^[A-Za-z_][A-Za-z0-9_]*=/.test(words[i]) || words[i] === "sudo" || words[i] === "env" || words[i] === "time")) i++;
  const w = words[i] ?? "";
  return (w.split("/").filter(Boolean).pop() ?? w).slice(0, 32);
}

/** 调用的签名：一般工具就是工具名；执行类取“工具名:程序名”，否则主力工具是 exec 时整场会并成一条。 */
export function sigOf(tool: string, command: string | null): string {
  if (command === null) return tool;
  const p = programOf(command);
  return p ? `${tool}:${p}` : tool;
}

/** 签名拆回工具名与程序名（给界面写标题用）。 */
export function sigParts(sig: string): { tool: string; program: string | null } {
  const i = sig.indexOf(":");
  return i < 0 ? { tool: sig, program: null } : { tool: sig.slice(0, i), program: sig.slice(i + 1) };
}

/** 一行摘要：第一行非空文字；sentence 为真时只取到第一句。超过 max 的截掉（界面另有省略号）。 */
export function headline(text: string, sentence = false, max = 240): string {
  const line = text.split("\n").find((l) => l.trim() !== "")?.trim() ?? "";
  if (!sentence) return line.slice(0, max);
  const m = /^.*?(?:[。！？!?]|\.(?=\s|$))/.exec(line);
  return (m ? m[0] : line).slice(0, max);
}
