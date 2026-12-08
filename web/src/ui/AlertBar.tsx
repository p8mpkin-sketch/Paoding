// 任务页的告警条（焚决 19 YH12 ③）：状态条下面一条，只在有还作数的告警时出现。
// 告警是全栈的规则写在运行流水里的（scripts/alerts.py：该派会话却没有、会话接连失败、等配置、申请等太久、
// 模型端点出错多、上下文快满、交付闸退回多次、会话被叫收尾），盯跑的人走开了照样落下；这里每 5 秒按游标读一次新的，
// 还作不作数按服务端给的 run 与在途租约判（model/alerts）。流水是运行时的事、不进事件账，回放时不读、不显示。
import { useEffect, useState } from "react";
import { CircleAlert, Info } from "lucide-react";
import { ApiError } from "../api/client";
import type { AlertRow } from "../api/telemetry-types";
import { useServices } from "../app/context";
import { alertLine, currentAlerts } from "../model/alerts";
import type { ViewModel } from "../model/viewmodel";
import { AGENT_POLL_MS } from "./live";

/** 这道题流水里的告警：live 时每 AGENT_POLL_MS 按游标读新的（页面不可见时跳过）；后端没有这个端点（404）就不再读。 */
export function useAlertRows(pid: string, live: boolean): AlertRow[] {
  const { api } = useServices();
  const [rows, setRows] = useState<AlertRow[]>([]);
  useEffect(() => {
    setRows([]);
    if (!live) return;
    let alive = true;
    let after = 0;
    let gone = false;
    const pull = async () => {
      if (gone) return;
      try {
        const page = await api.alerts(pid, after);
        if (!alive) return;
        after = page.next_after;
        if (page.items.length) setRows((had) => [...had, ...page.items]);
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) gone = true; // 旧的后端没有运行流水：不再读，告警条不出现
      }
    };
    void pull();
    const t = setInterval(() => { if (globalThis.document?.visibilityState !== "hidden") void pull(); }, AGENT_POLL_MS);
    return () => { alive = false; clearInterval(t); };
  }, [api, pid, live]);
  return rows;
}

type Props = { pid: string; vm: ViewModel; live: boolean };

export function AlertBar({ pid, vm, live }: Props) {
  const rows = useAlertRows(pid, live);
  if (!live) return null;
  const active = new Set(vm.leases.filter((l) => l.active).map((l) => l.id));
  const on = currentAlerts(rows, { run: vm.run, active, nowTs: vm.nowTs });
  if (on.length === 0) return null;
  return (
    <section className="alertbar" data-alertbar={on.length} aria-label="运行告警">
      <ul role="status" aria-live="polite">
        {on.map((a) => {
          const l = alertLine(a, vm.nowTs);
          const Icon = a.level === "warn" ? CircleAlert : Info;
          return (
            <li key={`${a.alert}:${a.key}`} data-alert={a.alert} data-level={a.level}>
              <Icon aria-hidden="true" />
              <span className="ab-line">
                <b>{l.word}</b>
                {l.why && <span className="ab-why">（{l.why}）</span>}
                <span className="ab-ago t2">{l.ago}</span>
                {l.hint && <span className="ab-hint t2">{l.hint}</span>}
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
