// 扩权卡的纯函数（runtime-grants §7.1）。只帮人读，不替人判：原文对照只是字面查找，不作任何判断依据。

/** 题面按空行分段，找出提到申请地址的段：先找 host:port 原样，找不到再找 host。段号从 1 起。 */
export function mentionsOf(statement: string, target: string): { para: number; text: string; exact: boolean }[] {
  const host = target.includes(":") ? target.slice(0, target.lastIndexOf(":")) : target;
  const paras = statement.split(/\n\s*\n/).map((p) => p.trim()).filter((p) => p !== "");
  const hit = (needle: string) => paras.flatMap((text, i) => (needle && text.includes(needle) ? [{ para: i + 1, text }] : []));
  const exact = hit(target);
  if (exact.length) return exact.map((m) => ({ ...m, exact: true }));
  return host === target ? [] : hit(host).map((m) => ({ ...m, exact: false }));
}

/** 段号写成带圈数字（① 到 ⑳），更多的写成 §n。 */
export const paraMark = (n: number): string => (n >= 1 && n <= 20 ? String.fromCodePoint(0x245f + n) : `§${n}`);

/** 人在扩权卡上把申请的端口改宽（执行模型重做 §7.3）：只这个端口、同一台主机的一段端口、整台主机。 */
export type Widen = { mode: "one" } | { mode: "span"; lo: string; hi: string } | { mode: "all" };

/** 改宽之后批成的地址；填得不对时返回要给人看的那句话。服务端另有同一套检查，这里只是不让人白提一次。 */
export function widened(pattern: string, w: Widen): { pattern: string } | { error: string } {
  if (w.mode === "one") return { pattern };
  const k = pattern.lastIndexOf(":");
  const host = pattern.slice(0, k), port = Number(pattern.slice(k + 1));
  if (w.mode === "all") return { pattern: `${host}:*` };
  if (!/^\d+$/.test(w.lo.trim()) || !/^\d+$/.test(w.hi.trim())) return { error: "端口段的两头都要填数字" };
  const lo = Number(w.lo), hi = Number(w.hi);
  if (lo < 1 || hi > 65535 || lo >= hi) return { error: "端口段要在 1 到 65535 之间，前一个比后一个小" };
  if (port < lo || port > hi) return { error: `端口段要盖住申请的 ${port}` };
  return { pattern: `${host}:${lo}-${hi}` };
}

/** 风险从哪来，给人读的一句。rows 为 null 是旧事件（申请时没有记下）。 */
export function riskSource(rows: (number | null)[] | null, k: number): string {
  if (rows === null) return "风险表查得（旧申请未记行号）";
  const r = rows[k];
  return r === null || r === undefined ? "风险表未命中，按缺省 r2" : `风险表第 ${r} 条`;
}

/** 画像哪几轴变了：[轴, 前, 后]。 */
export function profileChanges<P extends Record<string, string>>(before: P, after: P): [string, string, string][] {
  return (Object.keys(before) as (keyof P & string)[]).filter((k) => before[k] !== after[k]).map((k) => [k, before[k], after[k]]);
}
