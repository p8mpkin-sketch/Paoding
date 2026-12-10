"""脚本化假 CLI（3.4.5 的 1、2、7）。离线预备阶段代替真 CLI，接受同一组参数。

它做真 CLI 在这条链上该做的事，但“想什么”由脚本决定：
- 每一步先向 ANTHROPIC_BASE_URL 发一次 /v1/messages（带 ANTHROPIC_API_KEY，即任务令牌），让代理计量；
- 再执行一个工具：内置工具只认 --tools 列出的那些，--restricted 下文件工具不出工作目录；
  MCP 工具经 --mcp-config 里的地址调用（initialize → tools/list → tools/call），等一次调用至多 MCP_TOOL_TIMEOUT 毫秒
  （与真 CLI 同名的环境变量，缺省 30 秒），超了这一轮异常退出；
- 按 stream-json 输出事件：首个 system/init，末行 result。

脚本（JSON，路径由 PD_FAKE_SCRIPT 给出）：{"steps": [...], "resume_steps": [...]}。每次续接都跑 resume_steps；
脚本里有 "resumes": [[...], [...], ...] 时，第 n 次续接跑第 n 份，用完了就一步也不跑（续接计数记在脚本旁的
`<脚本>.resumed`）。每一轮拿到的提示词（-p）逐行追加到脚本旁的 `<脚本>.prompts`，测试拿它看续接词。
步骤：{"tool": 名, "input": {...}, "say"?: 自述} | {"say": 自述}（只说话、不调工具的一回合）| {"exit": 码}
| {"hang": 秒}。
say 是同一条 assistant 消息里工具调用前的文字块（自述）。progress: n 在这一步的 assistant 消息之前先发 n 条思考进度事件
（type=system，subtype=thinking_tokens，与真 CLI 流式吐思考时的那种同形）。
input 里形如 "$r3.artifact" 的字符串替换为第 3 步工具结果的字段（步号从 0 起）；
字段可以逐级取，例如 "$r0.items.0.id"。
只用标准库；以 python -I 运行，不导入工作区里的任何东西。
"""

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def parse(argv: list[str]) -> dict[str, Any]:
    flags: dict[str, Any] = {}
    i = 0
    booleans = {"--verbose", "--bare", "--restricted", "--strict-mcp-config"}
    while i < len(argv):
        a = argv[i]
        if a in booleans:
            flags[a] = True
            i += 1
        elif a.startswith("-"):
            flags[a] = argv[i + 1]
            i += 2
        else:
            i += 1
    return flags


def emit(ev: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(ev, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def post(url: str, body: dict[str, Any], headers: dict[str, str]) -> tuple[int, Any]:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST", headers={"content-type": "application/json", **headers}
    )
    try:
        with urllib.request.urlopen(req, timeout=int(os.environ.get("MCP_TOOL_TIMEOUT", "30000")) / 1000) as r:
            data = r.read()
            return r.status, (json.loads(data) if data else None)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


class Mcp:
    def __init__(self, url: str) -> None:
        self.url, self.n = url, 0
        self.rpc(
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fakecli", "version": "0"}},
        )
        post(self.url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, {})
        self.tools = [t["name"] for t in self.rpc("tools/list", {})["tools"]]

    def rpc(self, method: str, params: dict[str, Any]) -> Any:
        self.n += 1
        _, out = post(self.url, {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}, {})
        if "error" in out:
            raise RuntimeError(out["error"]["message"])
        return out["result"]


def subst(v: Any, results: list[Any]) -> Any:
    if isinstance(v, str) and v.startswith("$r") and "." in v:
        n, path = v[2:].split(".", 1)
        cur = results[int(n)]
        for key in path.split("."):  # 逐级取：字典按键，数组按下标（"$r0.items.0.id"）
            cur = cur[int(key)] if isinstance(cur, list) else (cur or {}).get(key)
        return cur
    if isinstance(v, list):
        return [subst(x, results) for x in v]
    if isinstance(v, dict):
        return {k: subst(x, results) for k, x in v.items()}
    return v


def builtin(name: str, inp: dict[str, Any], allowed: list[str], restricted: bool, cwd: Path) -> tuple[bool, str]:
    if name not in allowed:
        return True, f"No such tool available: {name}"
    p = Path(inp.get("file_path") or inp.get("path") or ".")
    p = (cwd / p).resolve() if not p.is_absolute() else p.resolve()
    if restricted and p != cwd and cwd not in p.parents:
        return True, f"Access denied: {p} is outside the working directory"
    if name == "Read":
        return (False, p.read_text()) if p.is_file() else (True, "File does not exist")
    if name == "Write":
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(inp["content"])
        return False, f"Wrote {p}"
    if name == "Edit":  # 与真 CLI 同：old_string 留空且文件不在即新建；否则 old_string 须恰好出现一次
        old, new = inp.get("old_string", ""), inp.get("new_string", "")
        if not old:
            if p.exists():
                return True, "Cannot create new file - file already exists."
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(new)
            return False, f"Created {p}"
        if not p.is_file():
            return True, "File does not exist."
        text = p.read_text()
        n = text.count(old)
        if n != 1:
            return (
                True,
                "String to replace not found in file." if n == 0 else f"Found {n} matches of the string to replace.",
            )
        p.write_text(text.replace(old, new))
        return False, f"Updated {p}"
    if name == "Bash":  # 原生 Bash：在工作目录里照跑命令（评测台 baseline 的干跑用它连题目环境）
        r = subprocess.run(["sh", "-c", inp["command"]], cwd=cwd, capture_output=True, text=True, timeout=120)
        return r.returncode != 0, (r.stdout + r.stderr)[-8000:]
    if name == "Glob":
        return False, "\n".join(sorted(str(x) for x in p.glob(inp.get("pattern", "*"))))
    return True, f"{name} not simulated"


def main() -> None:
    def on_sigint(*_: object) -> None:  # 真 CLI：SIGINT 结束当前回合
        emit({"type": "result", "subtype": "interrupted", "is_error": True, "result": "interrupted"})
        sys.exit(130)

    signal.signal(signal.SIGINT, on_sigint)
    flags = parse(sys.argv[1:])
    script = json.loads(Path(os.environ["PD_FAKE_SCRIPT"]).read_text())
    steps = script.get("resume_steps", []) if "--resume" in flags else script.get("steps", [])
    sp = Path(os.environ["PD_FAKE_SCRIPT"])
    try:  # 脚本所在目录可能只读（模型容器里只读挂载）：记不下就不记
        with open(f"{sp}.prompts", "a", encoding="utf-8") as fp:
            fp.write(json.dumps(flags.get("-p", ""), ensure_ascii=False) + "\n")
    except OSError:
        pass
    if "--resume" in flags and "resumes" in script:
        counter = Path(f"{sp}.resumed")
        n = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(n + 1))
        steps = script["resumes"][n] if n < len(script["resumes"]) else []
    base, key = os.environ.get("ANTHROPIC_BASE_URL", ""), os.environ.get("ANTHROPIC_API_KEY", "")
    cfg = json.loads(Path(flags["--mcp-config"]).read_text())["mcpServers"]
    allowed = [t for t in flags.get("--tools", "").split(",") if t]
    restricted = bool(flags.get("--restricted"))
    cwd = Path.cwd().resolve()
    mcps = {name: Mcp(s["url"]) for name, s in cfg.items()}
    tools = allowed + [f"mcp__{n}__{t}" for n, m in mcps.items() for t in m.tools]
    sid = flags.get("--session-id") or flags.get("--resume")
    emit(
        {
            "type": "system",
            "subtype": "init",
            "session_id": sid,
            "tools": tools,
            "mcp_servers": [{"name": n, "status": "connected"} for n in mcps],
            "cwd": str(cwd),
        }
    )
    results: list[Any] = []
    turns, cost = 0, 0.0
    for step in steps:
        if "exit" in step:
            sys.exit(step["exit"])
        if "hang" in step:
            time.sleep(step["hang"])
            continue
        turns += 1
        st, msg = post(
            base.rstrip("/") + "/v1/messages",
            {"model": step.get("model", "claude-sonnet-5-5"), "max_tokens": 1024, "messages": []},
            {"x-api-key": key, "anthropic-version": "2023-06-01"},
        )
        if st != 200:
            emit(
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "result": f"API Error: {st} {json.dumps(msg)}",
                    "num_turns": turns,
                    "total_cost_usd": cost,
                }
            )
            sys.exit(1)
        for k in range(int(step.get("progress", 0))):
            emit(
                {
                    "type": "system",
                    "subtype": "thinking_tokens",
                    "session_id": sid,
                    "uuid": f"{turns}-{k}",
                    "estimated_tokens": 8 * (k + 1),
                    "delta": 8,
                }
            )
        if "tool" not in step:  # 只说话的一回合：没有工具调用
            emit(
                {
                    "type": "assistant",
                    "message": {
                        "model": msg.get("model", ""),
                        "usage": msg.get("usage", {}),
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": step.get("say", "")}],
                    },
                }
            )
            continue
        emit(
            {
                "type": "assistant",
                "message": {
                    "model": msg.get("model", ""),
                    "usage": msg.get("usage", {}),
                    "stop_reason": msg.get("stop_reason", "tool_use"),
                    "content": [
                        *([{"type": "thinking", "thinking": step["think"]}] if step.get("think") else []),
                        *([{"type": "text", "text": step["say"]}] if step.get("say") else []),
                        {"type": "tool_use", "id": f"t{turns}", "name": step["tool"], "input": step.get("input", {})},
                    ],
                },
            }
        )
        name, inp = step["tool"], subst(step.get("input", {}), results)
        if name.startswith("mcp__"):
            _, server, tool = name.split("__", 2)
            if server not in mcps or tool not in mcps[server].tools:
                err, out = True, f"No such tool available: {name}"
            else:
                r = mcps[server].rpc("tools/call", {"name": tool, "arguments": inp})
                err, out = r.get("isError", False), r.get("structuredContent")
        else:
            err, out = builtin(name, inp, allowed, restricted, cwd)
        results.append(out if isinstance(out, dict) else {"text": out, "is_error": err})
        emit(
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": f"t{turns}",
                            "is_error": err,
                            "content": out if isinstance(out, str) else json.dumps(out, ensure_ascii=False),
                        }
                    ]
                },
            }
        )
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "num_turns": turns,
            "total_cost_usd": cost,
            "session_id": sid,
        }
    )


if __name__ == "__main__":
    main()
