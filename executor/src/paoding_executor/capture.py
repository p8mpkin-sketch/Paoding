"""流式采集（§3.6.2）：命令输出边读边落盘，内存里只有一个读块。

`Capture` 是一个定长的落盘缓冲：前 `limit // 2` 字节顺序写，其后的字节写进一个环，
所以无论命令吐出多少，磁盘占用不超过 `limit`，留下的是头与尾（§3.2.2 的截断约定）。
`pump` 把一个子进程的输出逐块读进 `Capture`，并在墙钟到点时杀掉它。
`Follow` 做同样的采集，但不设时限、到时不杀：由一个线程一直读到命令自己结束（执行模型重做 17 §6.5 的
“到时不杀，转后台”）。等的人只等到自己愿意等的时候为止；之后命令照常跑、照常被采集。
"""

from __future__ import annotations

import os
import select
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator

CHUNK = 64 * 1024


class Capture:
    def __init__(self, limit: int, spool_dir: str | None = None):
        if limit < 2:
            raise ValueError("limit 至少 2 字节")
        self.limit, self.half = limit, limit // 2
        self._tail = limit - self.half
        self._f = tempfile.TemporaryFile(dir=spool_dir)
        self._ring = 0  # 环里下一个写入位置；进入环之后也是最旧字节的位置
        self.total = 0  # 命令实际吐出的字节数

    @property
    def stored(self) -> int:
        return min(self.total, self.limit)

    @property
    def truncated(self) -> bool:
        return self.total > self.limit

    def write(self, chunk: bytes) -> None:
        mv = memoryview(chunk)
        if self.total < self.limit:  # 顺序段：文件内容就是输出本身
            n = min(len(mv), self.limit - self.total)
            self._f.seek(self.total)
            self._f.write(mv[:n])
            self.total += n
            mv = mv[n:]
        while len(mv):  # 环：只保留最后 _tail 字节
            n = min(len(mv), self._tail - self._ring)
            self._f.seek(self.half + self._ring)
            self._f.write(mv[:n])
            self._ring = (self._ring + n) % self._tail
            self.total += n
            mv = mv[n:]

    def _segments(self) -> list[tuple[int, int]]:
        """留存内容在文件里的 (偏移, 长度)，按输出的先后排列。"""
        if not self.truncated:
            return [(0, self.total)]
        return [(0, self.half), (self.half + self._ring, self._tail - self._ring), (self.half, self._ring)]

    def chunks(self, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        """留存内容的 [start, end) 区间，逐块给出。"""
        end = self.stored if end is None else min(end, self.stored)
        pos = 0
        for off, length in self._segments():
            lo, hi = max(start, pos), min(end, pos + length)
            at = off + (lo - pos)
            while lo < hi:
                self._f.seek(at)
                data = self._f.read(min(CHUNK, hi - lo))
                if not data:
                    return
                yield data
                lo += len(data)
                at += len(data)
            pos += length

    def read(self, start: int = 0, end: int | None = None) -> bytes:
        return b"".join(self.chunks(start, end))

    def reader(self) -> _Reader:
        """留存内容的只读流，交给 Blob 仓库逐块写入。"""
        return _Reader(self)

    def close(self) -> None:
        self._f.close()

    def __enter__(self) -> Capture:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class _Reader:
    def __init__(self, cap: Capture):
        self._cap, self._pos = cap, 0

    def read(self, n: int = -1) -> bytes:
        end = self._cap.stored if n is None or n < 0 else min(self._cap.stored, self._pos + n)
        data = self._cap.read(self._pos, end)
        self._pos += len(data)
        return data


def pump(argv: list[str], cap: Capture, deadline_s: float) -> tuple[int | None, float]:
    """运行 argv，把标准输出与标准错误（合并以保序）逐块读进 cap。

    返回 (退出码, 耗时秒)。到 deadline_s 还没结束就杀掉子进程，退出码给 None。"""
    t0 = time.monotonic()
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
    assert p.stdout is not None
    fd = p.stdout.fileno()
    killed = False
    try:
        while True:
            left = deadline_s - (time.monotonic() - t0)
            if left <= 0:
                killed = True
                break
            ready, _, _ = select.select([fd], [], [], min(left, 1.0))
            if not ready:
                continue
            chunk = os.read(fd, CHUNK)
            if not chunk:  # 写端全部关闭：命令及其后代都结束了
                break
            cap.write(chunk)
    finally:
        if killed or p.poll() is None:
            if killed:
                p.kill()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        p.stdout.close()
    return (None if killed else p.returncode), time.monotonic() - t0


class Follow:
    """起一个子进程，由一个线程把它的输出（标准输出与标准错误合并，保序）逐块读进 cap，读到它自己结束为止。

    采集仍在本进程、在容器之外：命令转到后台之后走的是同一条采集路径，留档的出处因此不变。
    cap 只有一个文件句柄，读与写都要经 `lock`：命令还在跑的时候别人要读它的尾部。
    on_end 在采集线程里、输出读完并且子进程收场之后调一次；它抛出的错只记在 `error` 里，不往外冒。"""

    def __init__(self, argv: list[str], cap: Capture, on_end: Callable[[Follow], None] | None = None):
        self.cap, self.lock = cap, threading.Lock()
        self.code: int | None = None  # 子进程的退出码；被本进程杀掉的是负数
        self.took = 0.0
        self.error: BaseException | None = None
        self._t0 = time.monotonic()
        self._on_end = on_end
        self._done = threading.Event()
        self._p = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0
        )
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        out = self._p.stdout
        assert out is not None
        try:
            while chunk := os.read(out.fileno(), CHUNK):  # 写端全部关闭才到头：命令及其后代都结束了
                with self.lock:
                    self.cap.write(chunk)
        except OSError as e:
            self.error = e
        finally:
            try:
                self._p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._p.kill()
                self._p.wait()
            out.close()
            self.code, self.took = self._p.returncode, time.monotonic() - self._t0
            try:
                if self._on_end is not None:
                    self._on_end(self)
            except BaseException as e:  # noqa: BLE001  收尾是别人给的：它出错不能让“结束了”这件事丢掉
                self.error = e
            finally:
                self._done.set()

    @property
    def running(self) -> bool:
        return not self._done.is_set()

    @property
    def elapsed(self) -> float:
        return self.took if self._done.is_set() else time.monotonic() - self._t0

    def wait(self, timeout_s: float | None) -> bool:
        """等它结束（含收尾），至多 timeout_s 秒。返回结束了没有。到时不杀。"""
        return self._done.wait(timeout_s)

    def tail(self, limit: int) -> tuple[bytes, int]:
        """到此刻为止留存内容的最后 limit 字节，与命令到此刻吐出的总字节数。命令还在跑时也能读。"""
        with self.lock:
            stored = self.cap.stored
            return self.cap.read(max(0, stored - limit), stored), self.cap.total

    def cut(self) -> None:
        """不再等输出：杀掉本进程这一头的子进程（容器里的命令由调用方另行处理）。采集线程随即收尾。"""
        if self._p.poll() is None:
            self._p.kill()
