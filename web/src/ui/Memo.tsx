// 进度笔记与上下文接续在界面上的两种样子（焚决 24）：行尾的一句短说明，与点开后的卡片。
// 正文是登记过的内容（按哈希取），取回来按 model/memo.ts 排；取不到或读不懂就只留那一句，卡片退回原来的样子。
// 两类都是会话登记的（authored）：卡片仍按“叙述”语域排，进不了证据框。
import { useEffect, useState } from "react";
import type { ArtifactView } from "../api/types";
import { useServices } from "../app/context";
import { carryBrief, carryRows, memoLine, noteBrief, noteRows, parseCarry, parseNote, STATE_WORD, NOTE_MEDIA, type MemoRef, type MemoRow } from "../model/memo";
import { REGISTER_LABEL } from "../model/register";
import { shortHash } from "../model/text";
import { ArtifactCard, BlobText, Plain } from "./registers";

/** 取过的正文：按哈希寻址，内容不会变，留着免得来回切页面时重取。 */
const seen = new Map<string, string>();
const SEEN_MAX = 256;

/** 一份登记内容的正文。text 为 null 是还没取到；failed 是取不到。 */
export function useBlobText(hash: string): { text: string | null; failed: boolean } {
  const { api } = useServices();
  const [got, setGot] = useState<{ hash: string; text: string | null; failed: boolean }>({ hash, text: seen.get(hash) ?? null, failed: false });
  useEffect(() => {
    if (!hash) { setGot({ hash, text: null, failed: true }); return; }
    const had = seen.get(hash);
    if (had !== undefined) { setGot((g) => (g.hash === hash && g.text === had ? g : { hash, text: had, failed: false })); return; }
    let live = true;
    api.blob(hash).then(
      (b) => {
        const text = new TextDecoder("utf-8", { fatal: false }).decode(b);
        if (seen.size >= SEEN_MAX) seen.delete(seen.keys().next().value as string);
        seen.set(hash, text);
        if (live) setGot({ hash, text, failed: false });
      },
      () => { if (live) setGot({ hash, text: null, failed: true }); },
    );
    return () => { live = false; };
  }, [api, hash]);
  return got.hash === hash ? got : { text: null, failed: false };
}

/** 行尾的短说明：笔记写的是哪个事项、到哪了；接续是为什么换、带了什么。没取到正文之前不占位置。 */
export function MemoBrief({ m }: { m: MemoRef }) {
  const { text } = useBlobText(m.hash);
  if (text === null) return null;
  const note = m.kind === "note" ? parseNote(text) : null;
  const carry = m.kind === "carry" ? parseCarry(text) : null;
  const brief = note ? noteBrief(note) : carry ? carryBrief(carry) : "";
  if (!brief) return null;
  return <span className="memo-brief" data-memo-brief={m.kind}> · <Plain text={brief} /></span>;
}

function Rows({ rows }: { rows: MemoRow[] }) {
  return (
    <dl className="memo-rows">
      {rows.map((r) => (
        <div key={r.key} className="memo-row" data-memo-row={r.key} data-tone={r.tone}>
          <dt>{r.label}</dt>
          <dd>
            {r.lines.length === 0 ? <span className="t2">{r.empty}</span> : (
              <ul>
                {r.lines.map((l, i) => (
                  <li key={i}>
                    <Plain text={l.text} />
                    {l.refs && l.refs.length > 0 && <span className="memo-refs k-mono">{l.refs.join("、")}</span>}
                    {l.note && <span className="t2">（<Plain text={l.note} />）</span>}
                  </li>
                ))}
              </ul>
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** 点开一笔进度笔记或一次接续：各栏按平常的话排开；原文仍然看得到。 */
export function MemoCard({ a }: { a: ArtifactView }) {
  const { text, failed } = useBlobText(a.hash);
  const isNote = a.media_type === NOTE_MEDIA;
  if (failed) return <ArtifactCard a={a} />;
  if (text === null) return <p className="t2">读取中…</p>;
  const note = isNote ? parseNote(text) : null;
  const carry = isNote ? null : parseCarry(text);
  if (!note && !carry) return <ArtifactCard a={a} />;
  return (
    <blockquote className="reg reg-narrative memo" data-register="narrative" data-artifact={a.id} data-class={a.class} data-memo={isNote ? "note" : "carry"}>
      <span className="reg-label">{note ? REGISTER_LABEL.narrative : "系统拼接"}</span>
      {note && (
        <>
          <p className="memo-h"><b>进度笔记</b>{note.item && <span>「<Plain text={note.item} />」</span>}{note.state && <span className={`tk-tag${note.state === "dropped" ? " need" : ""}`}>{STATE_WORD[note.state]}</span>}</p>
          <Rows rows={noteRows(note)} />
          <p className="t2">这一笔是会话自己记的。“已确认”的每一条都带着依据的登记号，登记时系统核过它们存在、属于这个任务；没带或核不过的归在“没核实”。</p>
        </>
      )}
      {carry && (
        <>
          <p className="memo-h"><b>{memoLine({ kind: "carry", id: a.id, hash: a.hash, n: carry.n, lease: carry.lease })}</b>{carry.lease && <span className="k-mono t2">{carry.lease}</span>}</p>
          <Rows rows={carryRows(carry)} />
          <p className="t2">这一段是系统按操作记录与进度笔记拼出来的，没有调用模型；同样的记录拼出来的内容一字不差。里面引的笔记是会话写的，不能作依据。</p>
          {carry.user && (
            <details className="memo-raw" data-memo-opening>
              <summary>看新上下文开局拿到的那段话（{carry.user.length.toLocaleString("en-US")} 字）</summary>
              <pre className="output"><Plain text={carry.user} /></pre>
            </details>
          )}
        </>
      )}
      <p className="t2 memo-foot">{a.id} · 会话登记 · 不能作证据 · sha256 {shortHash(a.hash)}</p>
      <BlobText hash={a.hash} size={a.size} label="原始记录" />
    </blockquote>
  );
}
