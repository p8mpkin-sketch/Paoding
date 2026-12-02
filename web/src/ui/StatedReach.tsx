// 开题时即可访问（执行模型重做 §7.3、§9.1）：题面里写明的地址开题时就进了授权范围，没有另外出卡。
// 所以开题之后在这里固定列出：哪个地址、出自题面第几句。数据就是授权范围里规则的来源（from），
// 与新建页“开题后直接可以访问”那一行是同一份，这里不另算。看到不该开的当场撤销（revoke_scope，理由必填）。
import { useState } from "react";
import { ops } from "../api/ops";
import type { ScopeRule } from "../api/types";
import { btnClass } from "../kit";
import { Plain } from "./registers";
import { rejectText, useProposal } from "./useProposal";

export function StatedReach({ pid, scope, canWrite }: { pid: string; scope: ScopeRule[]; canWrite: boolean }) {
  // 撤销按规则在授权范围里的序号提：留着原序号，不能按筛过的下标数
  const rows = scope.flatMap((r, k) => (r.from ? [{ r, k, from: r.from }] : []));
  const [asking, setAsking] = useState<number | null>(null);
  const [reason, setReason] = useState("");
  const { busy, error, run } = useProposal(pid);
  if (rows.length === 0) return null;
  const revoke = async (k: number) => {
    if (await run([ops.revokeScope(k, reason.trim())], "撤销访问")) { setAsking(null); setReason(""); }
  };
  return (
    <section className="tk-stated" data-stated-reach aria-labelledby="tk-stated-h">
      <h3 id="tk-stated-h">新建时即可访问</h3>
      <ul>
        {rows.map(({ r, k, from }) => {
          const off = r.revoked !== undefined;
          return (
            <li key={k} data-stated-rule={k} data-revoked={off || undefined}>
              <span className={`k-mono${off ? " off" : ""}`}><Plain text={r.pattern} /></span>
              <span className="t2">原文第 {from.sentence} 句{from.picked ? " · 引用材料里的，新建时你勾上了" : ""}</span>
              {off ? <span className="t2" data-stated-off>已撤销（seq {r.revoked}）</span>
                : canWrite && asking !== k && <button type="button" className={btnClass("line", "sm")} data-action="stated-revoke" disabled={busy} onClick={() => { setAsking(k); setReason(""); }}>撤销</button>}
              {!off && asking === k && (
                <span className="tk-stated-ask">
                  <label>撤销的理由（必填）<input value={reason} maxLength={2000} disabled={busy} data-field="stated-revoke-reason" onChange={(e) => setReason(e.target.value)} /></label>
                  <button type="button" className={btnClass("zhu", "sm")} data-action="stated-revoke-go" disabled={busy || reason.trim() === ""} onClick={() => void revoke(k)}>撤销这个地址</button>
                  <button type="button" className={btnClass("bare", "sm")} data-action="stated-revoke-cancel" disabled={busy} onClick={() => setAsking(null)}>不撤了</button>
                </span>
              )}
            </li>
          );
        })}
      </ul>
      <p className="t2">这些地址写在原文里，新建时就开了，没有另外问你。看到不该开的，可以当场撤销，撤销后立即不通。</p>
      {rejectText(error) && <p className="error" data-reject>{rejectText(error)}</p>}
    </section>
  );
}
