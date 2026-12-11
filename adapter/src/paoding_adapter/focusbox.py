"""按题限时（焚决 25，`h2.sinan@6` 的 `broad_first.serial`）：串行的主循环在一个工作对象上连着做太久、最近又没有
新的已确认事实，就随工具返回提醒一句：先记一笔，换一件还没做过的，都过一遍再回来。只提醒，不拦任何工具。

入参全从账里来：活动清单的每条命令连同它落在哪个工作对象上（24 的 `carry.focus_of`，这里不另写一份）与执行留档
出处里的起止时刻，进度账的每一笔（只看它有没有新的已确认事实）。时刻只取出处里的，不读墙钟：此刻就是账上最后
一条命令结束的时刻，没有出处的调用（看账、记笔记）沿用它。回放时逐字节重算。

一趟：同一个工作对象连着的一段命令。中间夹着没连外面的命令（对象沿用上一个）不打断；换到别的对象再回来，算新的
一趟。这一遍的时限：离收尾的时间取 pass_share，夹在 [item_min_s, item_cap_s] 里、不超过离收尾的时间（同先广
后深的第一遍，19 YH5）；离收尾已经不到 item_min_s 就不提醒（换一件也做不出什么）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

NAME = "focus-box"  # 运行流水 tool 行的 nudge 键记这个名字（存亡账的读数签名 nudge:focus-box）


@dataclass(frozen=True)
class Step:
    """按账序的一行。命令：focus 是它落在的工作对象（还没有任何信号时 None），start、end 是出处里的起止（毫秒）。
    笔记：note 为真，fresh 是它带了几条新的已确认事实（核过编号的；没核过的不算）。"""

    note: bool = False
    focus: str | None = None
    start: int | None = None
    end: int | None = None
    fresh: int = 0


@dataclass(frozen=True)
class Run:
    """此刻手上这一趟：对象、从哪一刻起、最后一次新确认在哪一刻（这一趟里没有就是 None）、此刻。"""

    focus: str
    since: int
    confirmed: int | None
    now: int


@dataclass(frozen=True)
class Nudge:
    focus: str
    run_s: int  # 这一趟做了多久
    box_s: int  # 这一遍每件的时限
    quiet_s: int  # 最近多久没有新的已确认事实
    nth: int  # 这一趟第几次提醒


def box_s(ttc_s: float, p: Mapping[str, Any]) -> int | None:
    """这一遍每件的时限（秒）。离收尾不到 item_min_s：None（不提醒）。"""
    lo, hi = float(p["item_min_s"]), float(p["item_cap_s"])
    if ttc_s < lo:
        return None
    return int(min(max(ttc_s * float(p["pass_share"]), lo), hi, ttc_s))


def current(steps: Sequence[Step]) -> Run | None:
    """此刻手上这一趟。一条有对象的命令都没有（没有任何信号）：None，什么都不说。"""
    focus: str | None = None
    since = confirmed = now = None
    for s in steps:
        if s.note:
            if s.fresh and focus is not None and now is not None:
                confirmed = now  # 笔记没有自己的时刻：取它之前最后一条命令结束的时刻
            continue
        t0 = s.start if s.start is not None else now
        if s.focus is not None and s.focus != focus:
            focus, since, confirmed = s.focus, t0, None
        if s.end is not None:
            now = s.end if now is None else max(now, s.end)
    if focus is None or since is None or now is None:
        return None
    return Run(focus, since, confirmed, now)


def due(run: Run, box: int, said: Sequence[int]) -> Nudge | None:
    """该不该说。两条都要满足：这一趟超过了时限；最近半个时限里没有新的已确认事实。said 是这一趟已经说过的
    那几刻（毫秒，按先后）：说过以后要再过一个时限、且仍满足第二条，才再说一次。"""
    run_ms = run.now - run.since
    quiet_ms = run.now - max(run.since, run.confirmed if run.confirmed is not None else run.since)
    if run_ms <= box * 1000 or quiet_ms < box * 500:
        return None
    if said and run.now - said[-1] < box * 1000:
        return None
    return Nudge(run.focus, run_ms // 1000, box, quiet_ms // 1000, len(said) + 1)


def steps_of(
    rows: Sequence[Mapping[str, Any]],
    artifacts: Mapping[str, Mapping[str, Any]],
    notes: Sequence[Mapping[str, Any]],
) -> list[Step]:
    """活动清单（24 的 `carry.ledger_rows`，命令行带 focus）连同留档出处的起止、进度账每一笔的新确认数 → 步骤。"""
    fresh = {str(n["id"]): len(n.get("confirmed") or []) for n in notes}
    out: list[Step] = []
    for r in rows:
        if r.get("kind") == "exec":
            ex = (artifacts.get(str(r["id"])) or {}).get("exec") or {}
            out.append(Step(focus=r.get("focus"), start=_ms(ex.get("started_at")), end=_ms(ex.get("ended_at"))))
        elif r.get("kind") == "note":
            out.append(Step(note=True, fresh=fresh.get(str(r["id"]), 0)))
    return out


def _ms(v: Any) -> int | None:
    return v if type(v) is int and v > 0 else None


def words(n: Nudge, checkpoint: bool) -> str:
    """提醒的那一句（动态文字，随工具返回带，不进固定形态）。checkpoint：这个会话有没有进度账（24 开着）。"""
    first = "先用 checkpoint 记一笔（next 写回来从哪接），" if checkpoint else ""
    return (
        f"最近一直在 {n.focus} 上：这一趟做了约 {_dur(n.run_s)}，超过了这一遍每件的 {_dur(n.box_s)}，"
        f"最近 {_dur(n.quiet_s)} 没有新的已确认事实。{first}换一件还没做过的；都过一遍再回来。"
    )


def _dur(s: int) -> str:
    return f"{s // 60} 分钟" if s >= 60 else f"{s} 秒"
