"""盲判自己的模型调用：两种线格式的请求与应答，密钥只从环境变量取。"""

import json
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from lj_rig import CANARY

from liangju import jiage, model
from liangju.common import Refused
from liangju.model import TOOLS, HttpClient, JudgeModel, Ledger, ModelError, Toolbox, ToolCall, with_tools

ANTHROPIC = [
    {
        "model": "j-1",
        "usage": {"input_tokens": 10, "cache_read_input_tokens": 4, "output_tokens": 3},
        "content": [
            {"type": "text", "text": "查一下"},
            {"type": "tool_use", "id": "t1", "name": "search", "input": {"pattern": "MAX_BATCH ="}},
        ],
    },
    {
        "model": "j-1",
        "usage": {"input_tokens": 20, "output_tokens": 5},
        "content": [{"type": "text", "text": '{"verdict": "holds"}'}],
    },
]
OPENAI = [
    {
        "model": "j-2",
        "usage": {"prompt_tokens": 14, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 4}},
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "t1",
                            "type": "function",
                            "function": {"name": "search", "arguments": '{"pattern": "MAX_BATCH ="}'},
                        }
                    ],
                }
            }
        ],
    },
    {
        "model": "j-2",
        "usage": {"prompt_tokens": 20, "completion_tokens": 5},
        "choices": [{"message": {"content": '{"verdict": "holds"}'}}],
    },
]


@pytest.fixture
def server():
    state = {"replies": [], "seen": []}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            state["seen"].append((self.path, dict(self.headers), body))
            reply = state["replies"].pop(0)
            if isinstance(reply, int):  # 只回一个状态码
                self.send_response(reply)
                self.send_header("content-length", "0")
                self.end_headers()
                return
            if isinstance(reply, list):  # 流式：一条一条写；数字是停顿的秒数
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                try:
                    for part in reply:
                        if isinstance(part, int | float):
                            time.sleep(part)
                            continue
                        line = part if isinstance(part, str) else "data: " + json.dumps(part, ensure_ascii=False)
                        self.wfile.write((line + "\n\n").encode())
                        self.wfile.flush()
                except OSError:
                    pass  # 对面等不及先断了
                return
            data = (reply if isinstance(reply, str) else json.dumps(reply)).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{srv.server_address[1]}"
    yield state
    srv.shutdown()


def cfg(server, wire):
    return JudgeModel.load(
        {
            "name": "j",
            "version": "1",
            "wire": wire,
            "url": server["url"],
            "key_env": "LIANGJU_TEST_KEY",
            "max_tokens": 64,
        }
    )


@pytest.mark.parametrize(
    ("wire", "replies", "path"), [("anthropic", ANTHROPIC, "/v1/messages"), ("openai", OPENAI, "/chat/completions")]
)
def test_tool_round_trip_on_both_wires(server, monkeypatch, wire, replies, path):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    server["replies"] = list(replies)
    text, turns = with_tools(HttpClient(cfg(server, wire)), "系统提示", "核对这条", Toolbox(CANARY / "snapshot"), 4)
    assert text == '{"verdict": "holds"}' and len(turns) == 2
    assert turns[0].calls == [ToolCall("t1", "search", {"pattern": "MAX_BATCH ="})]
    assert turns[0].usage == {"input": 10, "cached_input": 4, "output": 3} and turns[0].model.startswith("j-")
    (p1, h1, first), (p2, _, second) = server["seen"]
    assert p1 == p2 == path and len(first["tools"]) == len(TOOLS) and first["temperature"] == 0.0
    sent = json.dumps(second, ensure_ascii=False)
    assert "relay/config.py:3:MAX_BATCH = 16" in sent and "核对这条" in sent  # 工具的结果回给了模型
    low = {k.lower(): v for k, v in h1.items()}
    key = low.get("x-api-key") or low.get("authorization", "")
    assert "sk-test" in key and "sk-test" not in json.dumps(first)
    if wire == "anthropic":
        assert first["system"] == "系统提示" and second["messages"][-1]["content"][0]["type"] == "tool_result"
    else:
        assert first["messages"][0] == {"role": "system", "content": "系统提示"}
        assert second["messages"][-1]["role"] == "tool" and second["messages"][-2]["tool_calls"][0]["id"] == "t1"


def test_bad_endpoint_answers_are_model_errors(server, monkeypatch):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    for wire, reply in (("openai", {"choices": []}), ("openai", "不是 JSON"), ("anthropic", "[1]")):
        server["replies"] = [reply]
        with pytest.raises(ModelError):
            HttpClient(cfg(server, wire)).chat("s", [{"role": "user", "text": "u"}])
    dead = JudgeModel.load(
        {
            "name": "j",
            "version": "1",
            "wire": "openai",
            "url": "http://127.0.0.1:1",
            "key_env": "LIANGJU_TEST_KEY",
            "max_tokens": 64,
        }
    )
    with pytest.raises(ModelError):
        HttpClient(dead, timeout=2, pause=0.01, retry_for=0.2).chat("s", [{"role": "user", "text": "u"}])


def test_registration_and_key(server, monkeypatch):
    monkeypatch.delenv("LIANGJU_TEST_KEY", raising=False)
    with pytest.raises(Refused):
        HttpClient(cfg(server, "openai"))  # 没有密钥：不启动
    with pytest.raises(Refused):
        JudgeModel.load({"name": "j", "version": "1", "wire": "别的", "url": "u", "key_env": "K"})
    with pytest.raises(Refused):
        JudgeModel.load({"name": "j", "wire": "openai", "url": "u", "key_env": "K"})
    full = {"name": "j", "version": "1", "wire": "openai", "url": "u", "key_env": "K"}
    assert JudgeModel.load({**full, "max_tokens": 8192}).max_tokens == 8192
    for cap in ({}, {"max_tokens": 0}, {"max_tokens": -1}, {"max_tokens": "4096"}, {"max_tokens": True}):
        with pytest.raises(Refused, match="输出上限"):  # 输出上限必填，没有缺省
            JudgeModel.load({**full, **cap})


@pytest.mark.parametrize(
    ("wire", "reply", "stop"),
    [
        ("anthropic", {"stop_reason": "end_turn", "usage": {"output_tokens": 5}, "content": []}, "end_turn"),
        ("anthropic", {"stop_reason": "max_tokens", "usage": {"output_tokens": 5}, "content": []}, "max_tokens"),
        ("anthropic", {"usage": {"output_tokens": 64}, "content": []}, "max_tokens"),  # 端点没报，用量到了上限
        ("anthropic", {"usage": {"output_tokens": 63}, "content": []}, ""),
        ("openai", {"choices": [{"finish_reason": "stop", "message": {"content": "好"}}]}, "stop"),
        ("openai", {"choices": [{"finish_reason": "length", "message": {"content": "好"}}]}, "max_tokens"),
        ("openai", {"usage": {"completion_tokens": 64}, "choices": [{"message": {"content": "好"}}]}, "max_tokens"),
        ("openai", {"choices": [{"message": {"content": "好"}}]}, ""),
    ],
)
def test_the_stop_reason_is_read_back_and_a_capped_answer_is_told_apart(
    server, monkeypatch, tmp_path, wire, reply, stop
):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    server["replies"] = [reply]
    turn = HttpClient(cfg(server, wire)).chat("s", [{"role": "user", "text": "u"}])
    assert turn.stop == stop and server["seen"][0][2]["max_tokens"] == 64  # 送去的上限就是登记的那个数
    ledger = Ledger(tmp_path / "calls.jsonl")
    ledger.add("段", "盲号", turn, attempt=2)
    ledger.reject("段", "盲号", "原文", attempt=2, invalid="max_tokens")
    (row,) = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert (row["stop"], row["attempt"]) == (stop, 2) and "text" not in row  # 流水里有停止原因，没有输出
    (kept,) = [json.loads(x) for x in (tmp_path / "calls_rejected.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kept == {"stage": "段", "blind": "盲号", "attempt": 2, "invalid": "max_tokens", "text": "原文"}


# ---------------------------------------------------------------- 流式、等网络的时限与重试

A_STREAM = [
    {"type": "message_start", "message": {"model": "j-1", "usage": {"input_tokens": 10, "cache_read_input_tokens": 4}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    ": ping",
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "查"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "一下"}},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "t1", "name": "search"}},
    {
        "type": "content_block_delta",
        "index": 1,
        "delta": {"type": "input_json_delta", "partial_json": '{"pattern": "MAX'},
    },
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '_BATCH ="}'}},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 3}},
    {"type": "message_stop"},
]
O_STREAM = [
    {"model": "j-2", "choices": [{"index": 0, "delta": {"role": "assistant", "content": "查"}}]},
    {"model": "j-2", "choices": [{"index": 0, "delta": {"reasoning_content": "想一想", "content": "一下"}}]},
    {
        "choices": [
            {
                "index": 0,
                "delta": {
                    "tool_calls": [
                        {"index": 0, "id": "t1", "function": {"name": "search", "arguments": '{"pattern": "MAX'}}
                    ]
                },
            }
        ]
    },  # noqa: E501
    {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '_BATCH ="}'}}]}}]},
    {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    {
        "choices": [],
        "usage": {"prompt_tokens": 14, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 4}},
    },
    "data: [DONE]",
]
STREAMS = {"anthropic": A_STREAM, "openai": O_STREAM}


def quick(server, wire, **kw):
    return HttpClient(cfg(server, wire), **{"pause": 0.01, "retry_for": 5.0, **kw})


def ask(client):
    return client.chat("s", [{"role": "user", "text": "u"}])


@pytest.mark.parametrize("wire", ["anthropic", "openai"])
def test_the_answer_is_received_as_a_stream_and_reads_the_same_as_a_whole_one(server, monkeypatch, wire):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    server["replies"] = [list(STREAMS[wire])]
    turn = ask(quick(server, wire))
    assert turn.text == "查一下" and turn.calls == [ToolCall("t1", "search", {"pattern": "MAX_BATCH ="})]
    assert turn.usage == {"input": 10, "cached_input": 4, "output": 3} and turn.model.startswith("j-")
    assert turn.stop in ("tool_use", "tool_calls")
    sent = server["seen"][0][2]
    assert sent["stream"] is True and (wire == "anthropic" or sent["stream_options"] == {"include_usage": True})


@pytest.mark.parametrize("wire", ["anthropic", "openai"])
def test_a_stream_cut_off_at_the_output_cap_is_told_apart(server, monkeypatch, wire):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    cut = {
        "anthropic": [*A_STREAM[:5], {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}, A_STREAM[-1]],
        "openai": [O_STREAM[0], {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]}, "data: [DONE]"],
    }
    server["replies"] = [cut[wire]]
    assert ask(quick(server, wire)).stop == "max_tokens"


@pytest.mark.parametrize("wire", ["anthropic", "openai"])
def test_waiting_on_the_network_has_its_own_short_limit_and_is_retried(server, monkeypatch, wire):
    """两次收到字节之间等得太久，就是等网络超时：断开重试，不用等到整次调用的上限。"""
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    stream = STREAMS[wire]
    server["replies"] = [[*stream[:2], 5, *stream[2:]], list(stream)]  # 第一次写到一半挂住 5 秒
    client = quick(server, wire, idle=0.3)
    began = time.monotonic()
    assert ask(client).text == "查一下"
    assert time.monotonic() - began < 3 and client.network_retries == 1 and len(server["seen"]) == 2
    server["replies"] = [[*stream[:2], 5]] * 2  # 每次都挂住：试够了才算没做成，错误里带试了几次
    with pytest.raises(ModelError, match="等网络超过了 0.3 秒") as e:
        ask(quick(server, wire, idle=0.3, retry_for=0.45))
    assert (e.value.network, e.value.tries, e.value.final) == (True, 2, True)


def test_a_model_that_writes_slowly_is_not_a_network_wait_but_the_whole_call_still_has_a_limit(server, monkeypatch):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    slow = []
    for part in A_STREAM:  # 每条之间停 0.1 秒：一直有字节来，不算等网络
        slow += [part, 0.1]
    server["replies"] = [slow]
    client = quick(server, "anthropic", idle=0.5)
    assert ask(client).text == "查一下" and client.network_retries == 0
    server["replies"] = [[": ping", 0.1] * 100]  # 一直有字节来，但整次调用有上限
    with pytest.raises(ModelError, match="整次调用超过了 0.5 秒的上限"):
        ask(quick(server, "anthropic", timeout=0.5, idle=0.3, retry_for=0))


def test_which_errors_are_retried_and_which_are_not(server, monkeypatch):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    for status in (429, 500, 503, 529):  # 限流与服务端错误：重试
        server["replies"], server["seen"][:] = [status, list(A_STREAM)], []
        client = quick(server, "anthropic")
        assert ask(client).text == "查一下" and client.network_retries == 1
    for wire, half in (("anthropic", A_STREAM[:-1]), ("openai", O_STREAM[:4])):  # 回答收到一半：重试
        server["replies"], server["seen"][:] = [list(half), list(STREAMS[wire])], []
        client = quick(server, wire)
        assert ask(client).text == "查一下" and client.network_retries == 1
    for wire in ("anthropic", "openai"):  # 一行收到一半就断了：也是回答只收到一半，重试，不算「回的不是 JSON」
        whole = STREAMS[wire]
        cut = "data: " + json.dumps(whole[1], ensure_ascii=False)[:-7]
        server["replies"], server["seen"][:] = [[whole[0], cut], list(whole)], []
        client = quick(server, wire)
        assert ask(client).text == "查一下" and client.network_retries == 1
    busy = {"type": "error", "error": {"type": "overloaded_error", "message": "忙"}}
    server["replies"] = [[A_STREAM[0], busy], list(A_STREAM)]
    assert ask(quick(server, "anthropic")).text == "查一下"
    for status in (400, 401, 404):  # 请求本身不对：不重试
        server["replies"], server["seen"][:] = [status, list(A_STREAM)], []
        with pytest.raises(ModelError, match=f"HTTP {status}") as e:
            ask(quick(server, "anthropic"))
        assert (e.value.network, e.value.tries, len(server["seen"])) == (False, 1, 1)
    server["replies"], server["seen"][:] = ["不是 JSON", list(A_STREAM)], []  # 应答形状不对：不重试
    with pytest.raises(ModelError):
        ask(quick(server, "anthropic"))
    assert len(server["seen"]) == 1
    server["replies"] = [503] * 200  # 一直不行：试到时间的上限才放弃
    began = time.monotonic()
    with pytest.raises(ModelError) as e:
        ask(quick(server, "anthropic", retry_for=0.5, pause=0.02))
    assert e.value.tries >= 4 and e.value.final and 0.5 <= time.monotonic() - began < 3


def test_retries_are_capped_by_time_not_by_count_even_for_errors_that_come_back_at_once(monkeypatch):
    """解析不了域名、连接被拒这样立刻报错的，也要等到同一个上限：端点坏上几分钟，不能十来秒就放弃。"""
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    dead = JudgeModel.load(
        {"name": "m", "version": "v", "wire": "openai", "url": "http://127.0.0.1:1", "key_env": "LIANGJU_TEST_KEY",
         "max_tokens": 64}
    )  # fmt: skip
    began = time.monotonic()
    with pytest.raises(ModelError) as e:  # 真的连一个没人听的端口：立刻被拒
        HttpClient(dead, retry_for=1.0, pause=0.02).chat("s", [{"role": "user", "text": "u"}])
    assert e.value.network and e.value.final and e.value.tries >= 5 and 1.0 <= time.monotonic() - began < 4

    # 缺省的上限是几分钟。用假的钟走一遍：每次立刻报错，一共等到 RETRY_FOR 秒，两次之间越等越久、至多 PAUSE_MAX
    now, slept = [0.0], []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    def refused(*a, **kw):
        raise ModelError("解析不了域名", network=True)

    monkeypatch.setattr(model, "time", types.SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    client = HttpClient(dead)
    monkeypatch.setattr(client, "_once", refused)
    with pytest.raises(ModelError) as e:
        client.chat("s", [{"role": "user", "text": "u"}])
    assert model.RETRY_FOR >= 180 and sum(slept) == pytest.approx(model.RETRY_FOR)
    assert slept[:5] == [2.0, 4.0, 8.0, 16.0, 30.0] and max(slept) == model.PAUSE_MAX
    assert e.value.tries == len(slept) + 1 == client.network_retries + 1


STOP = {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}
# 真的端点在开头的事件里就带着输入的数与一个占位的输出数：「两个键都在」不等于给了用量
A_START = {"type": "message_start", "message": {"model": "j-1", "usage": {"input_tokens": 10, "output_tokens": 1}}}
NO_USAGE = {
    # OpenAI 格式：有结束原因，但带用量的那一片到达之前连接断了
    "用量的那一片没到就断了": ("openai", O_STREAM[:-2]),
    # OpenAI 格式：端点不理会要用量的那个选项，流以 [DONE] 正常收尾，从头到尾没有用量
    "正常收尾但从头到尾没有用量": ("openai", [*O_STREAM[:-2], O_STREAM[-1]]),
    # Anthropic 格式：末尾的事件只带停止原因、不带用量
    "末尾的事件不带用量": ("anthropic", [*A_STREAM[:-2], STOP, A_STREAM[-1]]),
    "末尾的事件不带用量而开头的事件带着输入与占位的输出": ("anthropic", [A_START, *A_STREAM[1:-2], STOP, A_STREAM[-1]]),
    "末尾的事件带的用量里没有输出的数": (
        "anthropic",
        [A_START, *A_STREAM[1:-2], {**STOP, "usage": {"input_tokens": 10}}, A_STREAM[-1]],
    ),
}


@pytest.mark.parametrize("case", list(NO_USAGE))
def test_an_answer_that_ends_without_usage_is_not_booked_as_zero(server, monkeypatch, tmp_path, case):
    """回答收全了而用量是空的：回答照用，流水里记「没有用量」，这份流水的花费算不出来，不悄悄算成零。"""
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    wire, stream = NO_USAGE[case]
    server["replies"] = [list(stream), list(STREAMS[wire])]
    client = quick(server, wire)
    turn = ask(client)
    assert turn.text == "查一下" and turn.calls and not turn.usage_known  # 回答本身是完整的，不重试
    assert client.network_retries == 0 and len(server["seen"]) == 1
    whole = ask(client)
    assert whole.usage_known and whole.usage["output"] == 3  # 给了用量的照常
    ledger = Ledger(tmp_path / "calls.jsonl", jiage.Pricing(jiage.load(), "deepseek-flash"))
    ledger.add("段", "盲号", whole)
    assert jiage.tally(ledger.rows)["converted_usd_milli"] is not None
    ledger.add("段", "盲号", turn)
    row = json.loads((tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert row["no_usage"] is True and (row["input"], row["cached_input"], row["output"]) == (None, None, None)
    assert "usd_micro" not in row and "usd_micro_peak" not in row
    t = jiage.tally(ledger.rows)
    assert (t["converted_usd_milli"], t["actual_usd_milli"], t["no_usage"], t["calls"]) == (None, None, 1, 2)


@pytest.mark.parametrize(
    ("wire", "reply", "known"),
    [
        ("anthropic", {"stop_reason": "end_turn", "usage": {"input_tokens": 9, "output_tokens": 5}, "content": []}, True),  # noqa: E501
        ("anthropic", {"stop_reason": "end_turn", "usage": {"input_tokens": 9}, "content": []}, False),  # 缺输出那一半
        ("anthropic", {"stop_reason": "end_turn", "usage": {"output_tokens": 5}, "content": []}, False),
        ("anthropic", {"stop_reason": "end_turn", "content": []}, False),
        ("openai", {"usage": {"prompt_tokens": 9, "completion_tokens": 5}, "choices": [{"message": {"content": "好"}}]}, True),  # noqa: E501
        ("openai", {"usage": {"prompt_tokens": 9}, "choices": [{"message": {"content": "好"}}]}, False),
        ("openai", {"choices": [{"message": {"content": "好"}}]}, False),
    ],
)  # fmt: skip
def test_a_whole_answer_that_is_not_streamed_is_held_to_the_same_rule(server, monkeypatch, wire, reply, known):
    """端点不认流式、一次回一个对象的：正文有了而用量缺了一半或全缺，同样是没有给用量，不记成 0。"""
    monkeypatch.setenv("LIANGJU_TEST_KEY", "sk-test")
    server["replies"] = [reply]
    turn = ask(quick(server, wire))
    assert turn.usage_known is known
    ledger = Ledger(None, jiage.Pricing(jiage.load(), "deepseek-flash"))
    ledger.add("段", "盲号", turn)
    assert ledger.rows[0].get("no_usage", False) is (not known) and ("usd_micro" in ledger.rows[0]) is known
