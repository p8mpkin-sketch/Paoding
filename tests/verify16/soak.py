#!/usr/bin/env python3
"""设计稿 17 §16 第 8 条的长版：用执行层现有的 Capture 与 pump，在容器外同时采集两条长命令的输出。

看三样：丢不丢（计数与命令自己报的行数逐字节对上）、断不断（话少的那一条每 5 分钟一行，行数对上）、
读的进程内存涨不涨（按时间记一列：起步、每 10 分钟、结束）。

用法（在仓库根目录；只建一个名叫 v16soak 的容器，结束时删掉；留存写在一个临时目录里，结束时删掉）：
  python3 tests/verify16/soak.py 60            # 分钟数；云端那一遍是 60
  python3 tests/verify16/soak.py 240 > soak240.json
可选：--image python:3.12-slim   --spool <留存放哪个目录，要有 300 MB 空间>
把最后那段 JSON 贴回来即可。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "executor" / "src"))
from paoding_executor.capture import Capture, pump  # noqa: E402

NAME = "v16soak"
LINE = 100  # 话多的那一条每行 100 字节
RATE = 10000  # 每秒多少行，约 1 MB/s
TICK_S = 300  # 话少的那一条多久说一行
SAMPLE_S = 30  # 多久读一次内存
REPORT_S = 600  # 报的那一列多久一格
CHATTY_LIMIT = 256 * 1024 * 1024
SPARSE_LIMIT = 1024 * 1024


def chatty(minutes: int) -> str:
    return (
        "import sys,time\n"
        "t0=time.time()\n"
        "n=0\n"
        f"while time.time()-t0<{minutes * 60}:\n"
        f"  for _ in range({RATE // 10}):\n"
        f"    sys.stdout.write('%019d '%n+'x'*{LINE - 21}+'\\n'); n+=1\n"
        "  sys.stdout.flush(); time.sleep(0.1)\n"
        "sys.stdout.write('END %d\\n'%n)"
    )


def sparse(minutes: int) -> str:
    ticks = minutes * 60 // TICK_S
    return (
        "import time\n"
        f"for i in range({ticks}):\n"
        f"  time.sleep({TICK_S}); print('tick',i,flush=True)\n"
        "print('END',flush=True)"
    )


def rss_kb() -> int | None:
    """这个进程此刻的常驻内存（KB）。Linux 与 macOS 的 ps 都认这个写法。"""
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True).stdout.strip()
    return int(out) if out.isdigit() else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("minutes", type=int)
    ap.add_argument("--image", default="python:3.12-slim")
    ap.add_argument("--spool", default="")
    a = ap.parse_args()
    out: dict[str, object] = {"minutes": a.minutes, "platform": sys.platform}

    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
    up = subprocess.run(
        ["docker", "run", "-d", "--init", "--name", NAME, a.image, "sleep", "infinity"], capture_output=True, text=True
    )
    if up.returncode != 0:
        print(json.dumps({"error": "容器起不来", "stderr": up.stderr[-300:]}, ensure_ascii=False))
        return 1

    def run(name: str, code: str, limit: int, spool: str) -> None:
        with Capture(limit, spool) as cap:
            rc, took = pump(["docker", "exec", NAME, "python", "-u", "-c", code], cap, a.minutes * 60 + 120)
            tail = cap.read(max(0, cap.stored - 400)).decode("utf-8", "replace").splitlines()
            out[name] = {
                "rc": rc,
                "took_s": round(took),
                "total": cap.total,
                "stored": cap.stored,
                "truncated": cap.truncated,
                "tail": tail[-2:],
            }

    try:
        with tempfile.TemporaryDirectory(dir=a.spool or None, prefix="v16soak-") as spool:
            threads = [
                threading.Thread(target=run, args=("chatty", chatty(a.minutes), CHATTY_LIMIT, spool)),
                threading.Thread(target=run, args=("sparse", sparse(a.minutes), SPARSE_LIMIT, spool)),
            ]
            t0 = time.monotonic()
            samples: list[tuple[int, int | None]] = [(0, rss_kb())]
            for t in threads:
                t.start()
            while any(t.is_alive() for t in threads):
                time.sleep(1)
                at = int(time.monotonic() - t0)
                if at - samples[-1][0] >= SAMPLE_S:
                    samples.append((at, rss_kb()))
            for t in threads:
                t.join()
            samples.append((int(time.monotonic() - t0), rss_kb()))
    finally:
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)

    c = out["chatty"]
    assert isinstance(c, dict)
    end = c["tail"][-1] if c["tail"] else ""
    n = int(end.split()[1]) if end.startswith("END ") else -1
    c["lines_reported"] = n
    c["expected_total"] = n * LINE + len(end) + 1 if n >= 0 else None
    c["no_loss"] = c["expected_total"] == c["total"]
    s = out["sparse"]
    assert isinstance(s, dict)
    ticks = a.minutes * 60 // TICK_S
    s["expected_total"] = sum(len(f"tick {i}\n") for i in range(ticks)) + len("END\n")
    s["no_gap"] = s["expected_total"] == s["total"]

    # 按时间的一列：起步、每 10 分钟最近的那一次读数、结束
    column = [{"at_s": samples[0][0], "rss_kb": samples[0][1]}]
    mark = REPORT_S
    for at, kb in samples[1:-1]:
        if at >= mark:
            column.append({"at_s": at, "rss_kb": kb})
            mark += REPORT_S
    column.append({"at_s": samples[-1][0], "rss_kb": samples[-1][1]})
    known = [kb for _, kb in samples if kb is not None]
    out["rss"] = {
        "column": column,
        "min_kb": min(known, default=None),
        "max_kb": max(known, default=None),
        "samples": len(samples),
    }
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
