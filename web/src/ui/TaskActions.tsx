// 开放道的人的点位（v5 第三期；地图 Q20、Q31、Q32，接口按地图 v0.9 §3.2 ③ 草案）：
// 采纳 / 不采纳 / 关闭（close_problem.feedback，带四顾）、叫停（halt）、追问（follow_up，剩余不够时附追加预算）。
// 每个都是一次提议（与 pd 同一条通道）；页面不推断能不能做，被拒就原样说出图服务的理由。
import * as Dialog from "@radix-ui/react-dialog";
import { Check, Square, X } from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError } from "../api/client";
import { ops } from "../api/ops";
import type { CardResponse } from "../api/types";
import { useServices } from "../app/context";
import { btnClass } from "../kit";
import { closeoutWord, type CloseoutAcceptance } from "./AcceptanceCard";
import { Plain } from "./registers";
import { rejectText, useProposal } from "./useProposal";

type Verdict = "adopted" | "rejected" | "none";
const ASK_TITLE: Record<Verdict, string> = { adopted: "采纳这次交付并结束任务？", rejected: "不采纳，结束任务？", none: "关闭这个任务？" };
const ASK_NOTE: Record<Verdict, string> = {
  adopted: "记为采纳。任务会关闭，结局仍是“已交付，未经判定”，不计入判定通过的数。想让它接着做，用下面的“接着问”。",
  rejected: "记为不采纳。任务会关闭，结局仍是“已交付，未经判定”，不计入判定通过的数。想让它接着做，用下面的“接着问”。",
  none: "不再让它接着做。已有的过程、文件与交付都留着，可以随时回看；关了之后不能再继续。",
};
const ASK_GO: Record<Verdict, string> = { adopted: "采纳并结束", rejected: "不采纳并结束", none: "关闭任务" };
const ASK_WHAT: Record<Verdict, string> = { adopted: "采纳", rejected: "不采纳", none: "关闭" };
const ASK_DEFAULT: Record<Verdict, string> = { adopted: "采纳交付", rejected: "不采纳交付", none: "人关闭" };

/** 采纳与不采纳：先读收尾卡，四顾有项就逐条确认（与验收同法），再关题并记反馈。 */
export function FeedbackButtons({ pid, head, disabled }: { pid: string; head: number; disabled: boolean }) {
  const [ask, setAsk] = useState<Verdict | null>(null);
  return (
    <>
      <button type="button" className={btnClass("bare", "sm")} data-action="reject-delivery" disabled={disabled} onClick={() => setAsk("rejected")}>不采纳</button>
      <button type="button" className={btnClass("ink", "sm")} data-action="adopt-delivery" disabled={disabled} onClick={() => setAsk("adopted")}><Check aria-hidden="true" />采纳</button>
      <CloseDialog pid={pid} head={head} ask={ask} onClose={() => setAsk(null)} />
    </>
  );
}

/** 关闭（做完模型停在等你的几种状态时）：与采纳同一张确认框，反馈记 none。 */
export function CloseButton({ pid, head, disabled }: { pid: string; head: number; disabled: boolean }) {
  const [ask, setAsk] = useState<Verdict | null>(null);
  return (
    <>
      <button type="button" className={btnClass("bare", "sm")} data-action="close-task" disabled={disabled} onClick={() => setAsk("none")}><X aria-hidden="true" />关闭</button>
      <CloseDialog pid={pid} head={head} ask={ask} onClose={() => setAsk(null)} />
    </>
  );
}

function CloseDialog({ pid, head, ask, onClose }: { pid: string; head: number; ask: Verdict | null; onClose: () => void }) {
  const { api } = useServices();
  const [card, setCard] = useState<CardResponse<CloseoutAcceptance> | null>(null);
  const [four, setFour] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const { busy, error, run } = useProposal(pid);
  useEffect(() => {
    if (!ask) return;
    let live = true;
    setCard(null); setFour([]);
    api.card<CloseoutAcceptance>(pid, "closeout", pid).then((c) => live && setCard(c), () => live && setCard(null));
    return () => { live = false; };
  }, [api, pid, head, ask]);
  const items = card?.card.fields.items ?? [];
  const left = items.filter((c) => !four.includes(c.item));
  const submit = async () => {
    if (!ask) return;
    const why = reason.trim() || ASK_DEFAULT[ask];
    const closeout = items.length && card ? { items: four, seen: { seq: card.as_of, card_hash: card.card_hash } } : undefined;
    if (await run([ops.closeWithFeedback(ask, why, closeout)], ASK_WHAT[ask])) onClose();
  };
  return (
    <Dialog.Root open={ask !== null} onOpenChange={(o) => { if (!o) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="k-overlay" />
        <Dialog.Content className="tl-modal" role="alertdialog" data-confirm-feedback={ask ?? ""} aria-describedby="tk-fb-note">
          <Dialog.Title>{ask ? ASK_TITLE[ask] : ""}</Dialog.Title>
          <p className="tl-note" id="tk-fb-note">{ask ? ASK_NOTE[ask] : ""}</p>
          {items.length > 0 && (
            <fieldset className="tk-four" data-closeout>
              <legend>结束前确认</legend>
              {items.map((c) => (
                <label key={c.item}><input type="checkbox" data-four={c.item} checked={four.includes(c.item)} onChange={(e) => setFour((x) => (e.target.checked ? [...x, c.item] : x.filter((y) => y !== c.item)))} /> {closeoutWord(c)}</label>
              ))}
            </fieldset>
          )}
          <label className="tl-f">说一句为什么（可空）<input value={reason} maxLength={2000} data-field="feedback-reason" onChange={(e) => setReason(e.target.value)} /></label>
          {rejectText(error) && <p className="error" data-reject>{rejectText(error)}</p>}
          <div className="tl-modal-f">
            <Dialog.Close className={btnClass("line", "sm")}>取消</Dialog.Close>
            <button type="button" className={btnClass(ask === "adopted" ? "ink" : "line", "sm")} data-action="confirm-feedback" disabled={busy || !card && items.length > 0 || left.length > 0} onClick={() => void submit()}>
              {ask ? ASK_GO[ask] : ""}
            </button>
            {left.length > 0 && <span className="t2"> 还有 {left.length} 项没确认</span>}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

/** 叫停：不再派新会话，在途的收到收尾轮，约一分钟内把已有结果交出来；之后还可以接着问。 */
/** action：同一页上有两处入口（页头、过程的进度带）时用来区分。idle：没有会话在途（正在安排、正在重试），停下就是不再派。 */
export function HaltButton({ pid, disabled, action = "halt", short = false, idle = false }: { pid: string; disabled: boolean; action?: string; /** 地方窄：只写“停下”，全称在提示里。 */ short?: boolean; idle?: boolean }) {
  const [open, setOpen] = useState(false);
  const { busy, error, run } = useProposal(pid);
  const word = idle ? "停下" : "停下并交付";
  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Trigger className={btnClass("line", "sm")} data-action={action} disabled={disabled} {...(short && !idle ? { title: word, "aria-label": word } : {})}><Square aria-hidden="true" />{short ? "停下" : word}</Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="k-overlay" />
        <Dialog.Content className="tl-modal" role="alertdialog" data-confirm-halt aria-describedby="tk-halt-note">
          <Dialog.Title>{word}？</Dialog.Title>
          <p className="tl-note" id="tk-halt-note">{idle
            ? "现在没有会话在做：停下之后不再派新的会话。之后你可以说一句让它继续，或者关闭任务。"
            : "它会先把手头的结果整理好交出来，大约 1 分钟；不交的话会直接停掉。交付后你还可以接着问，让它继续。"}</p>
          {rejectText(error) && <p className="error" data-reject>{rejectText(error)}</p>}
          <div className="tl-modal-f">
            <Dialog.Close className={btnClass("line", "sm")}>{idle ? "不停" : "继续跑"}</Dialog.Close>
            <button type="button" className={btnClass("ink", "sm")} data-action="confirm-halt" disabled={busy} onClick={async () => { if (await run([ops.halt("人叫停")], "叫停")) setOpen(false); }}>{word}</button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

/** 底部的输入条：交付之后是“接着问”（follow_up），还在做时是“补充一句”（hint）。 */
export function TaskDock({ pid, head, mode, disabled }: { pid: string; head: number; mode: "follow" | "hint"; disabled: boolean }) {
  const [text, setText] = useState("");
  const [add, setAdd] = useState("");
  const [needAdd, setNeedAdd] = useState(false);
  const { busy, error, run } = useProposal(pid);
  const send = async () => {
    const t = text.trim();
    if (!t) return;
    const milli = Math.round(Number(add) * 1000);
    const op = mode === "hint" ? ops.hintAdd(t) : ops.followUp(t, { seq: head }, needAdd && milli > 0 ? milli : undefined);
    const ok = await run([op], mode === "hint" ? "补充指导" : "追问");
    if (ok) { setText(""); setAdd(""); setNeedAdd(false); }
  };
  useEffect(() => {
    if (error instanceof ApiError && error.code === "over_budget") setNeedAdd(true);
  }, [error]);
  return (
    <div className="tk-dock" data-dock={mode}>
      <form className="tk-follow" onSubmit={(e) => { e.preventDefault(); void send(); }}>
        <label className="sr-only" htmlFor="tk-dock-in">{mode === "hint" ? "补充一句" : "接着问"}</label>
        <input id="tk-dock-in" value={text} maxLength={2000} disabled={disabled || busy} data-field={mode === "hint" ? "dock-hint" : "follow-up"}
          placeholder={mode === "hint" ? "补充一句，比如“只看开源版本”；下一步生效" : "接着问，比如“把 Postgres 后端也测一下”；它会接着之前的工作区做"}
          onChange={(e) => setText(e.target.value)} />
        {needAdd && (
          <label className="tk-add">追加 $<input inputMode="decimal" value={add} data-field="follow-up-add" aria-label="追加预算（美元）" onChange={(e) => setAdd(e.target.value)} /></label>
        )}
        <button type="submit" className={btnClass("ink", "sm")} data-action={mode === "hint" ? "send-hint" : "send-follow-up"} disabled={disabled || busy || !text.trim() || (needAdd && !(Number(add) > 0))}>发送</button>
      </form>
      {rejectText(error) && <p className="error" data-reject><Plain text={rejectText(error)!} />{needAdd && " 填一个追加金额再发。"}</p>}
    </div>
  );
}
