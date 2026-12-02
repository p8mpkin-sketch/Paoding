"""参照程序的替身：没有真模型、没有参照程序的镜像时，把原形适配这条链接通（测试与 CI 用）。

它接受适配给的那一组启动参数，做参照程序在这条链上该做的事，但不生成任何内容：
- 向 ANTHROPIC_BASE_URL 发几次 /v1/messages（带任务令牌），模型取 `--model`，让端点代理计量；
- 从那句固定的话里取出输出文件的位置，把一段定好的文字写进去；
- 按 stream-json 输出事件：首个 system/init，逐次调用一条 assistant，末行 result。

用它跑出来的冒烟记录带 `stand_in`，不算数：六条要拿参照程序本身去打勾。

PD_STANDIN（JSON，可缺）用来演各种毛病：
- calls：发几次调用（缺省 2）；models：逐次调用各用哪个模型（缺省都用 `--model`）
- extra_tools：启动事件里多报几样工具（演「带上了白名单之外的工具」）
- web_call：流水里记一次联网搜索的工具调用（演「关掉了却还是用上了」）
- skip_answer：不写输出文件；hang：先睡这么多秒；exit：以这个码退出
只用标准库；以 `python3 -I` 运行。
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

VERSION = "0.0.0 (stand-in)"
MARK = "pd-standin-memory.txt"  # 留在主目录里的一个文件：下一次要是还看得见它，就不是从干净状态开始的
BOOLEANS = {
    "--verbose",
    "--restricted",
    "--strict-mcp-config",
    "--disable-slash-commands",
    "--no-session-persistence",
    "--no-chrome",
    "--dangerously-skip-permissions",
}
FULL_TOOLS = ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebSearch", "WebFetch"]  # 不给 --tools 时自带的


def parse(argv: list[str]) -> dict[str, Any]:
    flags: dict[str, Any] = {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in BOOLEANS:
            flags[a] = True
            i += 1
        elif a.startswith("-") and i + 1 < len(argv):
            flags[a] = argv[i + 1]
            i += 2
        else:
            i += 1
    return flags


def emit(ev: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(ev, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def call(model: str) -> dict[str, Any]:
    req = urllib.request.Request(
        os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/messages",
        data=json.dumps({"model": model, "max_tokens": 16, "messages": [{"role": "user", "content": "…"}]}).encode(),
        method="POST",
        headers={"content-type": "application/json", "x-api-key": os.environ["ANTHROPIC_API_KEY"]},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            out: dict[str, Any] = json.loads(r.read())
            return out
    except urllib.error.HTTPError as e:
        return {"error": e.code}


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print(VERSION)
        return 0
    flags = parse(argv[1:])
    script = json.loads(os.environ.get("PD_STANDIN") or "{}")
    model = str(flags.get("--model", ""))
    home = Path(os.environ.get("HOME", "/nonexistent"))
    dirty = (home / MARK).exists()
    try:
        (home / MARK).write_text("上一次来过\n", encoding="utf-8")
    except OSError:
        pass
    # 不给 --tools（“能力完整”一档）时带上自带的全部工具，去掉 --disallowedTools 点名的
    off = {t for t in str(flags.get("--disallowedTools", "")).split(",") if t}
    given = [t for t in str(flags.get("--tools", "")).split(",") if t] if "--tools" in flags else FULL_TOOLS
    tools = [t for t in given if t not in off] + list(script.get("extra_tools") or [])
    surface = {"tools": tools, "mcp_servers": [], "skills": [], "slash_commands": [], "plugins": [], "agents": []}
    emit({"type": "system", "subtype": "init", "model": model, "home_dirty": dirty, **surface})
    if script.get("hang"):
        time.sleep(float(script["hang"]))
    models = list(script.get("models") or [model] * int(script.get("calls", 2)))
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    seen: dict[str, Any] = {}
    failed = False
    for m in models:
        got = call(m)
        if "error" in got:
            failed = True
            break
        emit({"type": "assistant", "message": {"model": got.get("model"), "usage": got.get("usage")}})
        if script.get("web_call"):
            use = {"type": "tool_use", "id": "w1", "name": "WebSearch", "input": {"query": "…"}}
            emit({"type": "assistant", "message": {"model": got.get("model"), "content": [use]}})
        seen[str(got.get("model"))] = {}
        for k in usage:
            usage[k] += int((got.get("usage") or {}).get(k) or 0)
    said = "替身的回答：没有读仓库，也没有回答问题。"
    where = re.search(r"写进 (\S+?)，写完就结束", str(flags.get("-p", "")))
    if where and not script.get("skip_answer") and not failed:
        Path(where.group(1)).write_text(said + "\n", encoding="utf-8")
    emit(
        {
            "type": "result",
            "is_error": failed,
            "num_turns": len(models),
            "result": said,
            "usage": usage,
            "modelUsage": seen,
        }
    )
    return int(script.get("exit", 1 if failed else 0))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
