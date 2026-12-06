// 智能体的求助（执行模型重做 17 §4.5、§9.4）：它问了什么、试过什么、要你给什么，就地回答。
// 回答走 hint 带 answers（与 pd 同一组字段）；答了之后它带着这句话接着做。材料没有另外的上传口：
// 贴在回答里（账号、路径、一段日志），与“补充一句”一样进它的下一次工具返回。
// 求助的内容是会话写的，按叙述语域显示，不是证据。
import { forwardRef, useState } from "react";
import { Send } from "lucide-react";
import type { Ask } from "../api/types";
import { ops } from "../api/ops";
import { btnClass } from "../kit";
import { Plain, Text } from "./registers";
import { rejectText, useProposal } from "./useProposal";

const MAX = 2000;

type Props = { pid: string; ask: Ask; canWrite: boolean; /** 这一条是状态条上“停了在等你”的那一条：表单直接展开。 */ primary?: boolean };

export const AskCard = forwardRef<HTMLTextAreaElement, Props>(function AskCard({ pid, ask, canWrite, primary = false }, ref) {
  const [text, setText] = useState("");
  const { busy, error, run } = useProposal(pid);
  const id = `ask-${ask.id}`;
  const send = async () => {
    const t = text.trim();
    if (!t) return;
    if (await run([ops.hintAnswer(t, [ask.id])], "回答求助")) setText("");
  };
  return (
    <div className="ask-card" data-ask-card={ask.id} data-wait={ask.wait || undefined} data-answered={ask.answered ? "" : undefined}>
      <p className="ask-q"><Text t={ask.question} block={false} /></p>
      {(ask.tried.length > 0 || ask.needs.length > 0) && (
        <dl className="ask-dl">
          {ask.tried.length > 0 && <><dt>试过的</dt><dd><ul>{ask.tried.map((x, k) => <li key={k}><Plain text={x.value} /></li>)}</ul></dd></>}
          {ask.needs.length > 0 && <><dt>要你给的</dt><dd><ul>{ask.needs.map((x, k) => <li key={k}><Plain text={x.value} /></li>)}</ul></dd></>}
        </dl>
      )}
      {ask.answered ? (
        <p className="t2" data-ask-answered>已回答（指导 <span className="k-mono">{ask.answered.hint}</span>，seq {ask.answered.seq}）。</p>
      ) : (
        <form className="ask-form" onSubmit={(e) => { e.preventDefault(); void send(); }}>
          <label htmlFor={id} className="ask-label">{primary ? "回答它，或把它要的材料贴在这里" : "回答这一条"}</label>
          <textarea id={id} ref={ref} value={text} maxLength={MAX} rows={primary ? 3 : 2} disabled={!canWrite || busy} data-field="ask-answer"
            placeholder="例如：用 reader 这个只读账号；或者贴一段它要的日志、一个文件路径"
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void send(); } }} />
          <div className="ask-f">
            <span className="t2">{text.length}/{MAX} · 发出后它带着这句话接着做</span>
            <button type="submit" className={btnClass(primary ? "zhu" : "line", "sm")} data-action="answer-ask" disabled={!canWrite || busy || !text.trim()}><Send aria-hidden="true" />回答</button>
          </div>
          {rejectText(error) && <p className="error" data-reject><Plain text={rejectText(error)!} /></p>}
        </form>
      )}
    </div>
  );
});
