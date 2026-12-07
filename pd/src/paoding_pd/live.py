"""数据目录的写者锁：运行中的全栈是这份事件日志唯一的写者，pd 不在它背后写。

全栈的图服务把状态放在内存里：起来时回放一遍日志，之后只认经它自己写下的事件。pd 以前在本机打开同一份日志直接
追加：事件落了盘，运行中的全栈看不见。提示进不了在途会话，追问记下了却没有新的一轮（“受理了却不动”），都要重启、
重放日志之后才生效。两件是同一个毛病（评测基建第四件，2026-12-06）。

现在全栈起服务时拿住数据目录里的写者锁，并在旁边留下自己的地址；pd 每次写之前先试着拿这把锁，不等：

- 拿得到：没有全栈在跑。在锁里先把日志里新的事件补读进来，再本机写，与以前一样。
- 拿不到：把同一批提议原样经那个地址交给全栈，由它写，在途会话下一轮工具返回里就带出来。
- 拿不到、过一会儿也找不到活着的全栈留下的地址：报错，不写。宁可不写，也不写到运行中的图服务背后。

锁用 flock：锁在打开的文件上，进程没了锁就放了，不会因为全栈崩溃留下一把死锁；同一个进程里另开一次文件也拿不到
（测试里全栈与 pd 同在一个进程，照样分得清）。地址文件可能是崩溃的全栈留下的，所以只认里面的进程还活着的。
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path

LOCK = "writer.lock"  # 数据目录里：写者锁（内容无意义，锁在打开的文件上）
ADDR = "writer.json"  # 数据目录里：持锁的全栈留下的 {"url", "pid"}
WAIT_S = 10.0  # 锁被正在写的 pd 占着（不到一秒）、或全栈刚拿到锁还没开服务时，最多等这么久


class WriterBusy(Exception):
    """数据目录的写者锁在别的写者手里。"""


@contextlib.contextmanager
def claim(home: Path) -> Iterator[bool]:
    """pd 一侧：试着拿写者锁，不等。拿到了给 True，出了这个块就放；拿不到给 False。"""
    home.mkdir(parents=True, exist_ok=True)
    with open(home / LOCK, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            mine = True
        except BlockingIOError:
            mine = False
        try:
            yield mine
        finally:
            if mine:
                fcntl.flock(f, fcntl.LOCK_UN)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # 别的用户的进程：活着
        return True
    return True


def address(home: Path) -> str | None:
    """持锁的全栈留下的地址；没有，或留下它的进程已经不在了，就是 None。"""
    try:
        doc = json.loads((home / ADDR).read_text(encoding="utf-8"))
        url, pid = doc["url"], int(doc["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return str(url) if url and _alive(pid) else None


class WriterLock:
    """全栈一侧：起服务时拿住写者锁，停机时放。正在写的 pd 占着时等它一会儿；等不到（另一套全栈占着）就报错。"""

    def __init__(self, home: Path, wait_s: float | None = None) -> None:
        home.mkdir(parents=True, exist_ok=True)
        self.home = home
        self._f = open(home / LOCK, "a")  # noqa: SIM115  锁随这个文件一直开着，release 时关
        end = time.monotonic() + (WAIT_S if wait_s is None else wait_s)
        while True:
            try:
                fcntl.flock(self._f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= end:
                    self._f.close()
                    raise WriterBusy(address(home) or "持锁的不是运行中的全栈") from None
                time.sleep(0.1)

    def announce(self, url: str) -> None:
        """留下地址：先写同目录的临时文件再换名，读的一方看到的总是整份。"""
        tmp = self.home / f".{ADDR}.tmp"
        tmp.write_text(json.dumps({"url": url, "pid": os.getpid()}), encoding="utf-8")
        os.replace(tmp, self.home / ADDR)

    def release(self) -> None:
        if self._f.closed:
            return
        with contextlib.suppress(OSError):
            (self.home / ADDR).unlink()
        self._f.close()  # 关了文件，锁就放了
