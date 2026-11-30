"""盲判自己的模型调用：直接连人指定的端点，不经过引擎，也不经过引擎的端点代理与预算账。

两种线格式都说（`anthropic`：Messages；`openai`：Chat Completions），因为盲判的模型要与各臂不同，可能在另一家。
密钥只从环境变量取，不进任何文件。每次调用的用量与停止原因记进盲判自己的流水（`judge_calls.jsonl`），与各臂的
花费分开。

输出上限（`max_tokens`）是登记里必填的一项，没有缺省：它决定一次回答会不会被截断，要由登记的人写明，并跟着写进
用这个模型做出来的记录。回答到了上限被截断时，`Turn.stop` 是 `max_tokens`（端点报了这个停止原因，或者端点没报、
用掉的输出 token 到了登记的上限）。

还有一套只读工具（`Toolbox`），给回原文抽样核对用：列目录、读文件的一段、按正则搜。它只看得到定版快照那个目录。
"""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from liangju import sousuo
from liangju.common import Refused
from liangju.jiage import Pricing
from liangju.sousuo import FILE_BYTES, SEARCH_HITS

ROOT = Path(__file__).resolve().parents[1]
READ_LINES = 200  # 一次至多读这么多行
SEARCH_SECONDS = 10.0  # 一次搜索的时间上限：超了按「没有搜到」处理，并记一笔


@dataclass(frozen=True)
class JudgeModel:
    name: str
    version: str
    wire: str  # anthropic | openai
    url: str  # 端点根地址，例如 https://api.anthropic.com 或 https://…/v1
    key_env: str  # 放密钥的环境变量名
    max_tokens: int  # 一次回答的输出上限（token）：必填，没有缺省
    temperature: float = 0.0

    @classmethod
    def load(cls, doc: dict[str, Any]) -> JudgeModel:
        missing = [k for k in ("name", "version", "wire", "url", "key_env") if not str(doc.get(k) or "").strip()]
        if missing:
            raise Refused(f"盲判的模型没有登记全，缺 {missing}：盲判不启动")
        if doc["wire"] not in ("anthropic", "openai"):
            raise Refused(f"wire 只取 anthropic 或 openai，不是 {doc['wire']!r}")
        cap = doc.get("max_tokens")
        if isinstance(cap, bool) or not isinstance(cap, int) or cap <= 0:
            raise Refused(
                f"模型没有登记输出上限（max_tokens 要是一个正整数，现在是 {cap!r}）：量具不替人取一个缺省的数，不启动"
            )
        keys = ("name", "version", "wire", "url", "key_env", "max_tokens", "temperature")
        return cls(**{k: doc[k] for k in keys if k in doc})


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class Turn:
    text: str
    calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=lambda: {"input": 0, "cached_input": 0, "output": 0})
    model: str = ""
    stop: str = ""  # 停止原因。`CAPPED`（max_tokens）= 到输出上限被截断；端点没报就是空
    # 端点有没有给这一次调用的用量。回答收全了而用量是空的（用量的那一片没到连接就断了、端点不理会要用量的
    # 那个选项、末尾的事件不带用量），`usage` 里是 0 但不能当 0 用：流水里记「没有用量」，花费算不出来
    usage_known: bool = True


CAPPED = "max_tokens"


def stop_reason(reported: Any, output: int, cap: int) -> str:
    """把端点报的停止原因归成一个词。到输出上限：端点这样报了（两种线格式各有各的说法），或用掉的输出到了登记的上限。"""
    said = str(reported or "")
    return CAPPED if said in (CAPPED, "length") or output >= cap else said


def record_fits(cfg: JudgeModel, cap: Any, temperature: Any) -> str | None:
    """一份合格记录（归类器的测试记录、盲判的自检记录）是在某个输出上限与温度下做的，现在的登记认不认它。
    回不认的原因，认就回 None。归类器与盲判用的是这同一条。

    记录里的上限高于登记里的上限：不认，要重测。上限调低以后截断会多出来，在更高的上限下合格说明不了它。
    低于或等于就认：调高上限不会让一份合格的记录变坏。温度不同：不认。记录里没有记这两样的（加这条规则之前
    做的记录）照旧认。"""
    if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap > cfg.max_tokens):
        return (
            f"记录是在输出上限 {cap} 下做的，高于现在登记的 {cfg.max_tokens}："
            "上限调低以后截断会多出来，这份记录说明不了它，要重测"
        )
    if temperature is not None and (
        isinstance(temperature, bool)
        or not isinstance(temperature, int | float)
        or float(temperature) != float(cfg.temperature)
    ):
        return f"记录是在温度 {temperature} 下做的，现在登记的是 {cfg.temperature}：温度不同，要重测"
    return None


class Client(Protocol):
    def chat(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Turn: ...


IDLE = 60.0  # 等网络的上限（秒）：连上端点、等到应答头、两次收到字节之间，各自至多等这么久
TOTAL = 600.0  # 整次调用的上限（秒）：模型慢慢写也算在内，到了就断开
# 网络层的错误重试到什么时候：按时间，不按次数。从这一次调用开始算，过了 RETRY_FOR 秒还不行才放弃。立刻报错的
# 错误（解析不了域名、连接被拒）与卡住半天才报的错误（握手不回）等的是同一个上限：端点坏上几分钟是常事，十来秒
# 就放弃会把一整份样本记成没做成。两次之间等 PAUSE、2×PAUSE、4×PAUSE……秒，至多 PAUSE_MAX 秒
# 这是一次调用一层的上限：一份盲判、一份自检要调好多次，端点一直不通时每次调用各等各的，合起来没有总上限
RETRY_FOR = 300.0
PAUSE = 2.0
PAUSE_MAX = 30.0
RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 529})  # 这些状态码算网络层的错误，重试


class ModelError(Exception):
    """端点没给出能用的回答（盲判没做成，不算任何一条臂的错）。

    `network`：是不是网络层的错误（连不上、断开、等网络超时、限流与服务端错误的状态码、回答收到一半）。
    `HttpClient` 自己会重试这一类；`tries` 是一共试了几次。`final`：该重试的已经重试过了（`HttpClient` 抛出来的
    都是），调用的人不要再包一层重试。"""

    def __init__(self, message: str, *, network: bool = False, tries: int = 1, final: bool = False) -> None:
        super().__init__(message)
        self.network, self.tries, self.final = network, tries, final


# 内部的消息形状：{"role": "user", "text": …}、{"role": "assistant", "text": …, "calls": [ToolCall]}、
# {"role": "tool", "id": …, "text": …}。两种线格式各自转换。


def _from_anthropic_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Anthropic 格式的流式事件拼回一次应答的形状（与不流式时端点回的那个对象相同）。没有收到结束事件就是只收到
    一半：算网络层的错误。"""
    doc: dict[str, Any] = {"model": "", "usage": {}, "content": [], "stop_reason": None}
    blocks: dict[int, dict[str, Any]] = {}
    partial: dict[int, str] = {}
    done = final = False
    for e in events:
        kind = e.get("type")
        if kind == "error":
            err = e.get("error") or {}
            busy = str(err.get("type")) in ("overloaded_error", "api_error", "rate_limit_error", "timeout_error")
            raise ModelError(f"端点在流里报错：{err.get('type')}: {err.get('message')}", network=busy)
        if kind == "message_start":
            msg = e.get("message") or {}
            doc["model"] = str(msg.get("model", ""))
            doc["usage"].update(msg.get("usage") or {})
        elif kind == "content_block_start":
            blocks[int(e.get("index", 0))] = dict(e.get("content_block") or {})
        elif kind == "content_block_delta":
            i, d = int(e.get("index", 0)), e.get("delta") or {}
            b = blocks.setdefault(i, {"type": "text", "text": ""})
            if d.get("type") == "text_delta":
                b["text"] = str(b.get("text", "")) + str(d.get("text", ""))
            elif d.get("type") == "input_json_delta":
                partial[i] = partial.get(i, "") + str(d.get("partial_json", ""))
        elif kind == "message_delta":
            doc["stop_reason"] = (e.get("delta") or {}).get("stop_reason") or doc["stop_reason"]
            given = {k: v for k, v in (e.get("usage") or {}).items() if v is not None}
            doc["usage"].update(given)
            # 输出的数只认末尾这个事件给的：开头的事件里也有一个输出的数（刚开始写时的占位），不是这次调用的用量
            final = final or (
                isinstance(given.get("output_tokens"), int) and not isinstance(given["output_tokens"], bool)
            )
        elif kind == "message_stop":
            done = True
    if not done:
        raise ModelError("回答只收到一半：流没有收到结束事件就断了", network=True)
    for i, b in sorted(blocks.items()):
        if b.get("type") == "tool_use":
            try:
                got = json.loads(partial[i]) if partial.get(i) else b.get("input") or {}
            except ValueError:
                got = {}
            b["input"] = got if isinstance(got, dict) else {}
        doc["content"].append(b)
    doc["usage_final"] = final  # 末尾的事件有没有真的给过输出的数：没有就是没有给用量
    return doc


def _from_openai_chunks(chunks: list[dict[str, Any]], finished: bool) -> dict[str, Any]:
    """Chat Completions 格式的流式分片拼回一次应答的形状。没有收到结束标记也没有停止原因，就是只收到一半。"""
    text: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    doc: dict[str, Any] = {"model": "", "usage": {}}
    finish = None
    for c in chunks:
        if isinstance(c.get("error"), dict):
            raise ModelError(f"端点在流里报错：{c['error'].get('message')}", network=True)
        doc["model"] = str(c.get("model") or doc["model"])
        if isinstance(c.get("usage"), dict):
            doc["usage"] = c["usage"]
        for choice in c.get("choices") or []:
            if int(choice.get("index", 0)) != 0:
                continue
            finish = choice.get("finish_reason") or finish
            d = choice.get("delta") or {}
            if d.get("content"):
                text.append(str(d["content"]))
            for t in d.get("tool_calls") or []:
                slot = calls.setdefault(int(t.get("index", 0)), {"id": "", "function": {"name": "", "arguments": ""}})
                slot["id"] = str(t.get("id") or slot["id"])
                f = t.get("function") or {}
                slot["function"]["name"] += str(f.get("name") or "")
                slot["function"]["arguments"] += str(f.get("arguments") or "")
    if not finished and finish is None:
        raise ModelError("回答只收到一半：流没有收到结束标记就断了", network=True)
    msg = {"content": "".join(text) or None, "tool_calls": [calls[i] for i in sorted(calls)]}
    return {**doc, "choices": [{"message": msg, "finish_reason": finish}]}


Streamed = tuple[list[dict[str, Any]], bool]  # 流式应答：各条事件，有没有收到 `[DONE]`


class HttpClient:
    """直接连登记的端点。回答按流式收（`stream`）：两次收到字节之间的间隔才是「等网络」，与模型本身写得慢分得开。

    三个时间：等网络的上限 `idle`（连上端点、等到应答头、两次收到字节之间，各自至多这么久）；整次调用的上限
    `timeout`（模型慢慢写也算在内）。网络层的错误在这里重试，按时间不按次数：从这次调用开始算，`retry_for` 秒之内
    出了网络层的错误就等一等再试（等 `pause`、2×`pause`、4×`pause`……秒，至多 `PAUSE_MAX`，也不等过那个上限），
    过了还不行才放弃；`retry_for` 给 0 就是不重试。4xx（限流与请求超时除外）与应答形状不对的不重试。
    重试了几次记在 `network_retries` 上。端点不认流式、照旧
    一次回一个 JSON 对象的，也照常读。"""

    def __init__(
        self,
        cfg: JudgeModel,
        timeout: float = TOTAL,
        *,
        idle: float = IDLE,
        retry_for: float = RETRY_FOR,
        pause: float = PAUSE,
    ) -> None:
        self.cfg, self.timeout, self.idle, self.retry_for, self.pause = cfg, timeout, idle, retry_for, pause
        key = os.environ.get(cfg.key_env, "")
        if not key:
            raise Refused(f"环境变量 {cfg.key_env} 里没有密钥：盲判不启动")
        self._key = key
        self.network_retries = 0  # 因网络层的错误重试了几次（各次调用合计）
        self._lock = threading.Lock()

    def _post(self, path: str, body: dict[str, Any], headers: dict[str, str]) -> Streamed | dict[str, Any]:
        """发一次请求。端点按流式回：回（各条事件，有没有收到 `[DONE]`）；端点一次回了一个 JSON 对象：回那个对象。"""
        req = urllib.request.Request(  # noqa: S310  地址由人登记
            self.cfg.url.rstrip("/") + path,
            data=json.dumps({**body, "stream": True}).encode("utf-8"),
            headers={"content-type": "application/json", "accept": "text/event-stream", **headers},
        )
        deadline = time.monotonic() + self.timeout
        events: list[dict[str, Any]] = []
        plain: list[bytes] = []
        finished = False
        try:
            with urllib.request.urlopen(req, timeout=min(self.idle, self.timeout)) as r:  # noqa: S310
                while True:
                    if time.monotonic() > deadline:
                        raise ModelError(f"整次调用超过了 {self.timeout:g} 秒的上限", network=True)
                    line = r.readline()
                    if not line:
                        break
                    if line.startswith(b"data:"):
                        data = line[5:].strip()
                        if data == b"[DONE]":
                            finished = True
                        elif data:
                            try:
                                got = json.loads(data)
                            except ValueError:  # 流里有一行没有收全（连接在一行的半中间断了）：与回答只收到一半同一种
                                raise ModelError("回答只收到一半：流里有一行没有收全", network=True) from None
                            if isinstance(got, dict):
                                events.append(got)
                    elif not events and not line.startswith((b"event:", b":", b"id:", b"retry:")):
                        plain.append(line)
        except urllib.error.HTTPError as e:
            raise ModelError(f"HTTP {e.code}: {e.reason}", network=e.code in RETRY_STATUS) from None
        except TimeoutError:
            raise ModelError(f"等网络超过了 {self.idle:g} 秒（连接、等应答或两次收到字节之间）", network=True) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            raise ModelError(f"{type(e).__name__}: {e}", network=True) from None
        except ValueError as e:
            raise ModelError(f"端点回的不是 JSON：{e}") from None
        if events or finished:
            return events, finished
        try:
            doc = json.loads(b"".join(plain))
        except ValueError as e:
            raise ModelError(f"端点回的不是 JSON：{e}") from None
        if not isinstance(doc, dict):
            raise ModelError("端点回的不是一个 JSON 对象")
        return doc

    def chat(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Turn:
        """一次调用。网络层的错误重试到 `retry_for` 秒；到了还不行，抛出去的错误带着一共试了几次。"""
        give_up = time.monotonic() + self.retry_for
        attempt = 0
        while True:
            attempt += 1
            try:
                return self._once(system, messages, tools)
            except ModelError as e:
                left = give_up - time.monotonic()
                if not e.network or left <= 0:
                    raise ModelError(str(e), network=e.network, tries=attempt, final=True) from None
                with self._lock:
                    self.network_retries += 1
                time.sleep(min(self.pause * 2 ** (attempt - 1), PAUSE_MAX, left))

    def _once(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Turn:
        return (
            self._anthropic(system, messages, tools)
            if self.cfg.wire == "anthropic"
            else self._openai(system, messages, tools)
        )

    def _anthropic(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> Turn:
        out: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                blocks: list[dict[str, Any]] = [{"type": "text", "text": m["text"]}] if m["text"] else []
                blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.args} for c in m["calls"]]
                out.append({"role": "assistant", "content": blocks})
            else:  # 工具结果并进同一条 user 消息
                block = {"type": "tool_result", "tool_use_id": m["id"], "content": m["text"]}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        body: dict[str, Any] = {
            "model": self.cfg.name,
            "max_tokens": self.cfg.max_tokens,
            "temperature": self.cfg.temperature,
            "system": system,
            "messages": out,
        }
        if tools:
            body["tools"] = [
                {"name": t["name"], "description": t["description"], "input_schema": t["schema"]} for t in tools
            ]
        got = self._post("/v1/messages", body, {"x-api-key": self._key, "anthropic-version": "2023-06-01"})
        doc = got if isinstance(got, dict) else _from_anthropic_events(got[0])
        content = doc.get("content") or []
        u = doc.get("usage") or {}
        return Turn(
            text="".join(b.get("text", "") for b in content if b.get("type") == "text"),
            calls=[ToolCall(b["id"], b["name"], b.get("input") or {}) for b in content if b.get("type") == "tool_use"],
            usage={
                "input": int(u.get("input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0)),
                "cached_input": int(u.get("cache_read_input_tokens", 0)),
                "output": int(u.get("output_tokens", 0)),
            },
            model=str(doc.get("model", "")),
            stop=stop_reason(doc.get("stop_reason"), int(u.get("output_tokens", 0)), self.cfg.max_tokens),
            # 流式：还要末尾的事件真的给过输出的数（开头事件里的那个数会把「两个键都在」哄过去）
            usage_known=_counted(u, "input_tokens", "output_tokens") and doc.get("usage_final", True) is True,
        )

    def _openai(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> Turn:
        out: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                row: dict[str, Any] = {"role": "assistant", "content": m["text"] or None}
                if m["calls"]:
                    row["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.args, ensure_ascii=False)},
                        }
                        for c in m["calls"]
                    ]
                out.append(row)
            else:
                out.append({"role": "tool", "tool_call_id": m["id"], "content": m["text"]})
        body: dict[str, Any] = {
            "model": self.cfg.name,
            "max_tokens": self.cfg.max_tokens,
            "temperature": self.cfg.temperature,
            "messages": out,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t["name"], "description": t["description"], "parameters": t["schema"]},
                }
                for t in tools
            ]
        body["stream_options"] = {"include_usage": True}  # 流式时用量在最后一片里，要明说才给
        got = self._post("/chat/completions", body, {"authorization": f"Bearer {self._key}"})
        doc = got if isinstance(got, dict) else _from_openai_chunks(*got)
        try:
            choice = doc["choices"][0]
            msg = choice["message"]
        except (KeyError, IndexError, TypeError):
            raise ModelError("端点的回答里没有 choices[0].message") from None
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except ValueError:
                args = {}
            calls.append(
                ToolCall(str(c.get("id", "")), str(c["function"]["name"]), args if isinstance(args, dict) else {})
            )
        u = doc.get("usage") or {}
        cached = int(
            (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or u.get("prompt_cache_hit_tokens", 0)
        )
        return Turn(
            text=str(msg.get("content") or ""),
            calls=calls,
            usage={
                "input": int(u.get("prompt_tokens", 0)) - cached,
                "cached_input": cached,
                "output": int(u.get("completion_tokens", 0)),
            },
            model=str(doc.get("model", "")),
            stop=stop_reason(choice.get("finish_reason"), int(u.get("completion_tokens", 0)), self.cfg.max_tokens),
            usage_known=_counted(u, "prompt_tokens", "completion_tokens"),
        )


def _counted(usage: dict[str, Any], *keys: str) -> bool:
    """端点给没给用量：输入与输出两个数都在才算给了。缺一个就是没有给，不拿 0 去补。"""
    return all(isinstance(usage.get(k), int) and not isinstance(usage.get(k), bool) for k in keys)


class Ledger:
    """盲判自己的调用流水：哪一段、哪份（盲号）、用量、停止原因、端点报回的模型标识。不带提示词，不带模型的输出。

    调用的人可以另外带几栏（`note`），例如这是第几次作答、输出不合规的是哪一种。

    每一行带这次调用的时刻（`at`）。给了 `pricing`（哪张价表、按哪个模型的行）时另带计价栏：按高峰价折算的数
    （`usd_micro_peak`）、实际计费（`usd_micro`，按这个时刻所在时段的单价）、按哪个时段算的（`period`）；
    节假日表没覆盖到而按高峰价算的标 `uncovered`；价表里没有这个模型的标 `unpriced`，两个数都不写。

    端点没有给用量的那一次调用（`Turn.usage_known` 是假）：三个用量写空、标 `no_usage`，不写计价栏，不记成 0。
    这样的一行让整份流水的花费算不出来（`jiage.tally`），与「有一行没有计价栏」是同一个办法：看得出来是缺了，
    不会悄悄算成零。回答本身照用，这一次调用不算没做成。"""

    # 留不合规输出原文的文件名后缀。仓库的 .gitignore 按它挡着，这类文件进不了仓库（有测试）
    REJECTED = "_rejected.jsonl"

    def __init__(
        self, path: Path | None, pricing: Pricing | None = None, clock: Callable[[], float] = time.time
    ) -> None:
        self.path, self._lock = path, threading.Lock()
        self.pricing, self.clock = pricing, clock
        self.rows: list[dict[str, Any]] = []
        self.rejected: list[dict[str, Any]] = []

    def add(self, stage: str, blind: str, turn: Turn, **note: Any) -> None:
        when = datetime.fromtimestamp(self.clock(), UTC)
        usage: dict[str, Any] = (
            dict(turn.usage) if turn.usage_known else {**dict.fromkeys(turn.usage), "no_usage": True}
        )
        row = {"stage": stage, "blind": blind, "model": turn.model, "stop": turn.stop, **usage, **note}
        row["at"] = when.isoformat(timespec="seconds")  # 这次调用记下来的时刻：实际计费按它所在的时段算
        if self.pricing is not None and turn.usage_known:
            row.update(self.pricing.row(turn.usage, when))
        with self._lock:
            self.rows.append(row)
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    def reject(self, stage: str, blind: str, text: str, **note: Any) -> None:
        """留下一次不合规的输出的原文，事后查得出它为什么不合规。不进流水：另放一个文件（流水的文件名后面接
        `_rejected`），与流水一样留在跑的那台机器上。"""
        row = {"stage": stage, "blind": blind, **note, "text": text}
        with self._lock:
            self.rejected.append(row)
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.with_name(self.path.stem + self.REJECTED).open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


# ---------------------------------------------------------------- 只读工具（只看得到快照目录）

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_dir",
        "description": '列出快照里一个目录下的文件与子目录。path 相对快照根，根目录写 "."。',
        "schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    },
    {
        "name": "read_file",
        "description": f"读快照里一个文件的一段，带行号。一次至多 {READ_LINES} 行；start 从 1 起。",
        "schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "start": {"type": "integer"}, "end": {"type": "integer"}},
            "required": ["path"],
        },
    },
    {
        "name": "search",
        "description": f"在快照的文本文件里按正则搜，回 路径:行号:该行。至多 {SEARCH_HITS} 处。可用 under 限定子目录。",
        "schema": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "under": {"type": "string"}},
            "required": ["pattern"],
        },
    },
]


class Toolbox:
    def __init__(self, root: Path, search_seconds: float = SEARCH_SECONDS) -> None:
        self.root = root.resolve()
        if not self.root.is_dir():
            raise Refused(f"快照目录不在：{root}")
        self.search_seconds = search_seconds
        self.timeouts = 0  # 有几次搜索超过了时间上限

    def _path(self, rel: str) -> Path:
        return sousuo.inside(self.root, rel)

    def _search(self, under: str, pattern: str) -> str:
        """子进程里搜，到时限就杀掉。超时的那一次按「没有搜到」回给模型（注明是超时），次数记在 `timeouts`。"""
        ask = json.dumps({"root": str(self.root), "under": under, "pattern": pattern})
        try:
            done = subprocess.run(  # noqa: S603  固定的命令：本解释器跑量具自己的搜索模块
                [sys.executable, "-m", "liangju.sousuo"],
                input=ask.encode("utf-8"),
                capture_output=True,
                cwd=ROOT,
                timeout=self.search_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            self.timeouts += 1
            limit = f"这次搜索超过了 {self.search_seconds:g} 秒的上限，已经停下"
            return f"{sousuo.MISS}（{limit}；换一个更简单的模式或缩小范围）"
        if done.returncode != 0:
            return "没做成：搜索进程没有正常结束"
        return done.stdout.decode("utf-8", "replace")

    def run(self, name: str, args: dict[str, Any]) -> str:
        try:
            if name == "list_dir":
                d = self._path(args.get("path", "."))
                rows = [f"{p.name}/" if p.is_dir() else p.name for p in sorted(d.iterdir()) if p.name != ".git"]
                return "\n".join(rows) or "（空目录）"
            if name == "read_file":
                p = self._path(args["path"])
                if p.stat().st_size > FILE_BYTES:
                    return "文件太大，不读"
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                start = max(1, int(args.get("start") or 1))
                end = min(len(lines), int(args.get("end") or start + READ_LINES - 1), start + READ_LINES - 1)
                body = "\n".join(f"{i}\t{lines[i - 1]}" for i in range(start, end + 1))
                return f"{args['path']} 第 {start}–{end} 行（共 {len(lines)} 行）\n{body}"
            if name == "search":
                return self._search(str(args.get("under") or "."), str(args["pattern"]))
            return f"没有这个工具：{name}"
        except (OSError, ValueError, KeyError, re.error, TypeError) as e:
            return f"没做成：{type(e).__name__}: {e}"


LAST_ROUND = "\n\n（查阅次数已到上限：现在直接给出结论，不要再调用工具。）"


def with_tools(client: Client, system: str, user: str, box: Toolbox, steps: int) -> tuple[str, list[Turn]]:
    """带只读工具的一次核对：模型想查就查，至多 `steps` 轮查阅；最后一轮的结果后面注明该下结论了。"""
    messages: list[dict[str, Any]] = [{"role": "user", "text": user}]
    turns: list[Turn] = []
    for i in range(steps + 1):
        turn = client.chat(system, messages, TOOLS)
        turns.append(turn)
        if not turn.calls or i == steps:
            break
        messages.append({"role": "assistant", "text": turn.text, "calls": turn.calls})
        note = LAST_ROUND if i == steps - 1 else ""
        for c in turn.calls:
            messages.append({"role": "tool", "id": c.id, "text": box.run(c.name, c.args) + note})
    return turns[-1].text, turns
