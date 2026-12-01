#!/usr/bin/env python3
"""设计稿 17 §16 的真机核对（会话后端这一半：第 1、7、9 条，顺带看第 6 条的开关）。

要真模型，所以由你在自己的机器上跑。它只起会话后端的命令行程序，不碰焚决的任何进程，
工作目录与 HOME 都是一个新建的临时目录。花费：十几次很短的请求，加两次要想一阵子的请求。

命令行程序从哪来，三种给法，按这个次序认：
  1. 它只在镜像里：V16_CLI_IMAGE=<镜像>（或 --image）。每一轮用 docker run 起一个用完即删的容器，
     临时目录挂在 /work，HOME 是 /work/home。镜像里的程序名缺省 claude，不是的话再给 V16_CLI。
     端点在这台电脑的回环上时容器够不到，用 V16_DOCKER_ARGS 加参数，例如
     V16_DOCKER_ARGS="--add-host=host.docker.internal:host-gateway"，端点写 host.docker.internal。
  2. 它在这台电脑上的某个路径：V16_CLI=<可执行文件的路径>（或 --cli）。
  3. 都不给：只认 PATH 里名叫 claude 的那一个。

端点与登录信息只经环境变量给，脚本没有对应的参数，也不把它们的值写进命令行或输出。
它原样转给命令行程序的环境变量：名字以 ANTHROPIC_、CLAUDE_、AWS_、GOOGLE_、SSL_、NODE_ 开头的，
以及各种写法的代理变量。镜像那种给法里按名字转（docker run -e 名字），值不出现在命令行上。

用法（端点与登录信息用那次实战的同一套；模型标识同那次实战）：
  export ANTHROPIC_BASE_URL=… ANTHROPIC_API_KEY=… V16_CLI_IMAGE=paoding-cli
  python3 tests/verify16/check_backend.py --model <模型标识>
可选：--rounds 12（续接多少次）  --skip-think（不跑第 9 条）
把最后那段 JSON 贴回来即可（里面没有登录信息，也没有题）。
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

PASS_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "AWS_", "GOOGLE_", "SSL_", "NODE_")
PASS_NAMES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "all_proxy",
)
TOOLS = "Read,Write,Edit,Glob,Grep"
HELP_FLAGS = ("--resume", "--session-id", "--autocompact", "--include-partial-messages", "--max-turns")
THINK = (
    "不要使用任何工具，也不要写代码。只靠推理：把 1 到 60 之间所有能写成两个正整数的平方和的数逐个找出来，"
    "每个给出一种写法，最后数一数一共多少个，再自己从头核对一遍。"
)


def passed_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.startswith(PASS_PREFIXES) or k in PASS_NAMES}


def redact(text: str) -> str:
    """出错时带回的那一小段报错里，把转给命令行程序的环境变量的值换成它的名字。"""
    for name, value in sorted(passed_env().items(), key=lambda kv: -len(kv[1])):
        if len(value) >= 6:
            text = text.replace(value, f"<{name}>")
    return text


class Cli:
    """怎么起命令行程序：直接起，或者在镜像里起。"""

    def __init__(self, cli: str, image: str, docker_args: list[str], work: str):
        self.image, self.work = image, work
        self.home = os.path.join(work, "home")
        os.makedirs(self.home)
        if image:
            self.via = "image"
            self.prog = cli or "claude"
            self.prefix = ["docker", "run", "--rm", "-i", "-v", f"{work}:/work", "-w", "/work", "-e", "HOME=/work/home"]
            self.prefix += ["-e", "LANG=C.UTF-8"]
            for name in sorted(passed_env()):
                self.prefix += ["-e", name]  # 只给名字，值由 docker 从这个进程的环境里取
            self.prefix += [*docker_args, image, self.prog]
            self.env = dict(os.environ)
            self.cwd: str | None = None
        else:
            self.via = "path" if cli else "PATH"
            name = cli or "claude"
            found = os.path.abspath(name) if os.sep in name else shutil.which(name)
            if not found or not os.access(found, os.X_OK):
                raise SystemExit(
                    f"找不到可执行的命令行程序（{name}）。三种给法：V16_CLI_IMAGE=<镜像>；"
                    "V16_CLI=<可执行文件的路径>；或者让 PATH 里有 claude。"
                )
            self.prog = found
            self.prefix = [found]
            self.env = passed_env() | {"HOME": self.home, "PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8"}
            self.cwd = work

    def popen(self, args: list[str]) -> subprocess.Popen[str]:
        return subprocess.Popen(
            self.prefix + args,
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def text(self, args: list[str]) -> str:
        p = subprocess.run(self.prefix + args, cwd=self.cwd, env=self.env, capture_output=True, text=True)
        return p.stdout.strip() or p.stderr.strip()[-300:]


def kind(ev: dict[str, object]) -> str:
    k = str(ev.get("type", "?"))
    if k == "stream_event":
        inner = ev.get("event")
        inner = inner if isinstance(inner, dict) else {}
        delta = inner.get("delta")
        delta = delta if isinstance(delta, dict) else {}
        k += f":{inner.get('type')}:{delta.get('type', '')}"
    if k == "system":
        k += f":{ev.get('subtype')}"
    return k


def run(
    cli: Cli, base: list[str], prompt: str, sid: str, resume: bool, extra: tuple[str, ...] = ()
) -> dict[str, object]:
    """跑一轮：结果事件、最长的静默、各类事件的计数。"""
    argv = [*base, "-p", prompt, *(["--resume", sid] if resume else ["--session-id", sid]), *extra]
    t0 = time.monotonic()
    stamps: list[float] = []
    kinds: dict[str, int] = {}
    result: dict[str, object] | None = None
    p = cli.popen(argv)
    assert p.stdout is not None and p.stderr is not None
    for line in p.stdout:
        stamps.append(time.monotonic() - t0)
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        k = kind(ev)
        kinds[k] = kinds.get(k, 0) + 1
        if ev.get("type") == "result":
            result = ev
    err = redact(p.stderr.read()[-300:])
    rc = p.wait()
    first = stamps[0] if stamps else None
    gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
    if first is not None:
        gaps.append(first)
    return {
        "rc": rc,
        "result": result,
        "took_s": round(time.monotonic() - t0, 1),
        "first_line_s": None if first is None else round(first, 1),
        "max_gap_s": round(max(gaps, default=0), 1),
        "kinds": kinds,
        "stderr_tail": err if rc else "",
    }


def usage(r: dict[str, object]) -> dict[str, object]:
    res = r["result"] if isinstance(r["result"], dict) else {}
    u = res.get("usage")
    u = u if isinstance(u, dict) else {}
    return {
        k: u.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
    }


def answer(r: dict[str, object]) -> str:
    res = r["result"] if isinstance(r["result"], dict) else {}
    return str(res.get("result", ""))


def main() -> int:
    ap = argparse.ArgumentParser(description="设计稿 17 §16：会话后端的真机核对")
    ap.add_argument("--model", default=os.environ.get("V16_MODEL", ""))
    ap.add_argument("--rounds", type=int, default=12)
    ap.add_argument("--cli", default=os.environ.get("V16_CLI", ""))
    ap.add_argument("--image", default=os.environ.get("V16_CLI_IMAGE", ""))
    ap.add_argument("--skip-think", action="store_true")
    a = ap.parse_args()

    work = tempfile.mkdtemp(prefix="v16-")
    os.chmod(work, 0o755)
    cli = Cli(a.cli, a.image, shlex.split(os.environ.get("V16_DOCKER_ARGS", "")), work)
    base = ["--output-format", "stream-json", "--verbose", "--bare", "--tools", TOOLS]
    if a.model:
        base += ["--model", a.model]

    out: dict[str, object] = {
        "via": cli.via,
        "image": a.image,
        "prog": cli.prog,
        "cli": cli.text(["--version"]),
        "model": a.model,
        "env_names": sorted(passed_env()),
    }
    helptext = cli.text(["--help"])
    out["help_has"] = {f: (f in helptext) for f in HELP_FLAGS}

    # 第 1 条：同一个会话标识连续续接很多次，上下文在不在
    sid = str(uuid.uuid4())
    word = "口令-" + secrets.token_hex(4)
    r = run(cli, base, f"记住这个口令，之后我会反复问你：{word}。现在只回答“记住了”。", sid, False)
    rounds: list[dict[str, object]] = [
        {"i": 0, "rc": r["rc"], "usage": usage(r), "took_s": r["took_s"], "stderr_tail": r["stderr_tail"]}
    ]
    ok = r["rc"] == 0
    for i in range(1, a.rounds + 1):
        if not ok:
            break
        ask = f"这是第 {i} 次续接。只回答两样：最开始我让你记住的口令原文；到现在为止我一共续接了你几次。"
        r = run(cli, base, ask, sid, True)
        text = answer(r)
        rounds.append(
            {
                "i": i,
                "rc": r["rc"],
                "word_ok": word in text,
                "count_ok": str(i) in text,
                "usage": usage(r),
                "took_s": r["took_s"],
                "stderr_tail": r["stderr_tail"],
            }
        )
        ok = r["rc"] == 0
    out["resume"] = {
        "rounds_done": len(rounds) - 1,
        "all_word_ok": ok and all(x.get("word_ok", True) for x in rounds),
        "all_count_ok": ok and all(x.get("count_ok", True) for x in rounds),
        "rounds": rounds,
    }

    # 第 9 条：一次要想很久的请求，流上最长静默多久；带不带分块输出各一次
    if not a.skip_think and ok:
        think: dict[str, object] = {}
        for name, extra in (("plain", ()), ("partial", ("--include-partial-messages",))):
            r = run(cli, base, THINK, str(uuid.uuid4()), False, extra)
            keep = ("rc", "took_s", "first_line_s", "max_gap_s", "kinds", "stderr_tail")
            think[name] = {**{k: r[k] for k in keep}, "usage": usage(r)}
        out["think"] = think
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
