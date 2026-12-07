"""试火台：排队、开题与等交付、读回模型、看门狗、总上限、复用、原形臂、试火记录。实例是测试里起的一个假的。"""

import argparse
import hashlib
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from lj_rig import ARMS, CANARY, QDOC, attempt
from test_tici import ANSWER, DELIVERED, FACTS

from liangju import huizong, jiage, pici, shihuotai, tici
from liangju.common import Refused, read_json, sha, write_json

MODEL = "deepseek-flash"  # 要在价表里：试火台按仓库里的那张价表折算
OVER = (10_000, 100)  # 这样一次调用按价表折 4 毫美元：超出 1 毫美元的每题次上限（引擎一侧最多多一次调用的输出）
ENGINE_ARMS = {n: {**a, "model": MODEL} for n, a in ARMS.items()}


class FakeInstance:
    """假的分析实例：收材料、开题，过一会儿交付；事件、预算视图、回答都照实例的样子给，导出写在数据目录下。

    `model(pid)` 定这道题的调用读回哪个模型；`deliver(pid)` 说这道题交不交付；`cost` 是预算视图里记的花费；
    `tokens` 是那一次调用的（输入，输出），试火台按价表折算的花费由它定（缺省折 1 毫美元，`OVER` 折 4 毫美元）。

    每道题开出来就有一个在途的会话（一条租约）：交付时释放；有人关题时照 `on_close` 办：`ok` 收下关题、过
    `linger` 秒会话停下（租约释放）；`stuck` 收下关题但会话一直不停；`refuse` 拒掉关题（四顾清单非空的题就是
    这样）；`down` 报错。`wall_close` 为真时像实例的哮天犬：开题写的墙钟到了还没交付，就由它关题、会话停下，不受
    四顾确认的约束。`wall_cap` 是实例的单题墙钟硬顶，开题要的墙钟比它高就照实例的样子拒开。"""

    def __init__(
        self,
        home: Path,
        *,
        delay=0.05,
        model=lambda pid: MODEL,
        deliver=lambda pid: True,
        cost=7,
        tokens=(1000, 100),
        on_close="ok",
        linger=0.0,
        wall_close=True,
        wall_cap=14_400,
    ):
        self.home, self.delay, self.model, self.deliver, self.cost = home, delay, model, deliver, cost
        self.tokens = tokens
        self.on_close, self.linger, self.wall_close, self.wall_cap = on_close, linger, wall_close, wall_cap
        self.closed: dict[str, dict] = {}  # pid → {at, reason, idem, actor, ts}
        self.refusals = 0
        (home / "human.token").write_text("tok\n", encoding="utf-8")
        self.blobs: dict[str, bytes] = {}
        self.artifacts: dict[str, dict] = {}
        self.opened: dict[str, dict] = {}  # pid → {at, body, materials}
        self.running = self.peak = 0
        self.lock = threading.Lock()
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, doc=None, raw=None):
                data = raw if raw is not None else json.dumps(doc).encode()
                self.send_response(code)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # 读端不要令牌（量具整理题次记录时也是这样读的）
                path = self.path.split("?")[0]
                if path == "/v1/health":
                    return self._send(200, {"ok": True})
                m = re.fullmatch(r"/v1/problems/([^/]+)/(events|budget)", path)
                if m and m[1] in fake.opened:
                    return self._send(200, fake.view(m[1], m[2]))
                if path.startswith("/v1/artifacts/"):
                    return self._send(200, fake.artifacts[path.rsplit("/", 1)[1]])
                if path.startswith("/v1/blobs/"):
                    return self._send(200, raw=fake.blobs[path.rsplit("/", 1)[1]])
                return self._send(404, {"ok": False})

            def do_PUT(self):
                assert self.headers["authorization"] == "Bearer tok"  # 写端要人的令牌
                data = self.rfile.read(int(self.headers["content-length"]))
                h = hashlib.sha256(data).hexdigest()
                fake.blobs[h] = data
                self._send(200, {"hash": h})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if self.path == "/v1/artifacts":
                    aid = f"art-{len(fake.artifacts) + 1}"
                    fake.artifacts[aid] = body
                    return self._send(200, {"ok": True, "id": aid})
                m = re.fullmatch(r"/v1/problems/([^/]+)/proposals", self.path)
                if m:
                    assert self.headers["authorization"] == "Bearer tok"  # 关题用的是人的令牌
                    (op,) = body["ops"]
                    assert op["op"] == "close_problem" and m[1] in fake.opened
                    if fake.on_close == "down":
                        return self._send(500, {"ok": False})
                    if fake.on_close == "refuse" and m[1] not in fake.closed:
                        fake.refusals += 1
                        refusal = {"ok": False, "code": "schema_error", "detail": "四顾清单非空，需人确认"}
                        return self._send(200, {"ok": False, "results": [refusal]})
                    asked = {"at": time.monotonic(), "reason": op["body"]["reason"], "idem": body["idem_key"]}
                    asked |= {"actor": {"kind": "human", "id": "human"}, "ts": int(time.time() * 1000)}
                    fake.closed.setdefault(m[1], asked)
                    return self._send(200, {"ok": True, "results": [{"ok": True}]})
                assert self.path == "/v1/problems"
                wall = body["ops"][1]["body"]["budget"]["wall_s"]
                if wall > fake.wall_cap:
                    detail = f"budget.wall_s={wall} 超过单题硬顶 {fake.wall_cap} 秒"
                    return self._send(
                        200, {"ok": False, "results": [{"ok": False, "code": "over_budget", "detail": detail}]}
                    )
                fake.open(body)
                self._send(200, {"ok": True})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    @property
    def spec(self) -> str:
        return f"{self.url},{self.home}"

    def open(self, body: dict) -> None:
        pid = body["id"]
        assert pid not in self.opened, "同一道题开了两遍"
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
        self.opened[pid] = {"at": time.monotonic(), "ts": int(time.time() * 1000), "body": body["ops"][1]["body"]}
        self.opened[pid]["done"] = False
        ws = self.home / "analyses" / pid  # 导出：与真实例的工作区导出同一种样子
        (ws / "artifacts").mkdir(parents=True)
        write_json(ws / "artifacts" / "aa.json", {**ANSWER, "stops": []})
        (ws / "facts.jsonl").write_text("".join(json.dumps(f) + "\n" for f in FACTS), encoding="utf-8")
        write_json(ws / "run.json", {"artifacts": {"ql:answer": "aa"}})
        write_json(ws / "ql.json", {"route": "question_led", "read": {"stop": ""}, "stats": {"on_defs": {}}})
        write_json(ws / "model_stats.json", {"truncated": 0, "upstream_timeouts": 0, "gave_up": 0})
        h = hashlib.sha256(DELIVERED.encode()).hexdigest()
        self.blobs[h] = DELIVERED.encode()
        self.artifacts[f"answer-{pid}"] = {"hash": h}

    def view(self, pid: str, what: str) -> dict:
        o = self.opened[pid]
        if what == "budget":
            return {"spent": {"usd_milli": self.cost}, "cap": o["body"]["budget"]}
        tin, tout = self.tokens(pid) if callable(self.tokens) else self.tokens
        cost = {"model": self.model(pid), "tokens_in": tin, "tokens_cached": 0, "tokens_out": tout}
        opened = {"gongfa": {"jie": 2, "digest": "gg"}, "budget": o["body"]["budget"]}
        evs = [
            {"seq": 1, "kind": "open_problem", "ts": o["ts"], "body": opened},
            {"seq": 2, "kind": "cost", "ts": 2000, "body": cost},
            {"seq": 3, "kind": "lease", "ts": 2500, "body": {"kind": "solve"}},
        ]
        end = {"seq": 8, "kind": "release", "ts": 8000, "body": {"lease": "l_3", "outcome": "done"}}
        if time.monotonic() - o["at"] >= self.delay and self.deliver(pid):
            if not o["done"]:
                o["done"] = True
                with self.lock:
                    self.running -= 1
            evs.append(end)
            evs.append(
                {"seq": 9, "kind": "deliver", "ts": 9000, "body": {"outcome": "answered", "answer": f"answer-{pid}"}}
            )
        wall = o["body"]["budget"].get("wall_s")
        due = wall is not None and time.time() * 1000 >= o["ts"] + wall * 1000
        if self.wall_close and due and end not in evs and pid not in self.closed:  # 哮天犬到墙钟关题
            dog = {"kind": "watchdog", "id": "dog"}
            self.closed[pid] = {"at": time.monotonic(), "reason": "wall_s", "actor": dog, "ts": int(time.time() * 1000)}
        c = self.closed.get(pid)
        if c:
            closing = {"seq": 20, "kind": "close_problem", "ts": c["ts"], "actor": c["actor"]}
            evs.append({**closing, "body": {"reason": c["reason"]}})
            if end not in evs and self.on_close != "stuck" and time.monotonic() - c["at"] >= self.linger:
                evs.append({**end, "seq": 21, "body": {"lease": "l_3", "outcome": "killed"}})
        return {"events": evs}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(shihuotai, "POLL_S", 0.02)
    monkeypatch.setattr(shihuotai, "STOP_POLL_S", 0.02)
    monkeypatch.setattr(shihuotai, "WALL_MARGIN_S", 0.0)  # 墙钟就是时限除以软线：时限 0.3 秒的题墙钟 1 秒


@pytest.fixture
def inst(tmp_path):
    made = []

    def make(name="home", **kw):
        (tmp_path / name).mkdir()
        made.append(FakeInstance(tmp_path / name, **kw))
        return made[-1]

    yield make
    for f in made:
        f.close()


def register(tmp_path, arms=ENGINE_ARMS, name="b", n=3, **over):
    """登记一个不带计划的批次。回 (批次目录, 题集文件, 配置文件)。"""
    qfile, cfg, afile = tmp_path / "questions.json", tmp_path / "cfg.yaml", tmp_path / f"{name}-arms.json"
    write_json(qfile, {**QDOC, "questions": QDOC["questions"][:n]})
    cfg.write_text("x: 1\n")
    write_json(afile, arms)
    argv = ["start", "--batch", str(tmp_path / name), "--id", name.upper(), "--purpose", "起点轮", "--arms", str(afile)]
    argv += ["--config", str(cfg), "--set-code", "SET-A", "--set-source", "手出", "--questions", str(qfile)]
    assert pici.main(argv) == 0
    if over:
        write_json(tmp_path / name / "batch.json", {**read_json(tmp_path / name / "batch.json"), **over})
    return tmp_path / name, qfile, cfg


def args(bdir, qfile, cfg, **kw):
    base = {"batch": str(bdir), "questions": str(qfile), "config": str(cfg), "instance": None, "arm": None}
    more = {
        "yuanxing": None,
        "reuse": None,
        "judge": None,
        "jobs": 4,
        "mode": "dry_run",
        "usd": None,
        "watchdog_s": None,
        "total_usd": None,
        "limit_usd": None,
    }
    return argparse.Namespace(**{**base, **more, **kw})


# ---------------------------------------------------------------- 排队、题号、归档


def test_the_arms_take_turns_at_going_first():
    jobs = shihuotai.queue(["q1", "q2"], ["B", "B2"], 2)
    assert [(j.question, j.rep, j.arm) for j in jobs] == [
        ("q1", 1, "B"), ("q1", 1, "B2"), ("q1", 2, "B2"), ("q1", 2, "B"),
        ("q2", 1, "B"), ("q2", 1, "B2"), ("q2", 2, "B2"), ("q2", 2, "B"),
    ]  # fmt: skip
    three = shihuotai.queue(["q1"], ["B", "F", "A0"], 3)
    assert [j.arm for j in three[::3]] == ["B", "F", "A0"] and len({j.key for j in three}) == 9


def test_a_run_has_one_fixed_name_and_reruns_and_lookalikes_are_told_apart():
    job = shihuotai.Job("B", "题/一", 1)
    pid = shihuotai.pid_of("S0-1", job)
    assert pid == shihuotai.pid_of("S0-1", job) and re.fullmatch(r"[a-z0-9-]+", pid)
    assert shihuotai.pid_of("S0-1", job, 2) == pid + "-r2"
    assert shihuotai.pid_of("S0-1", shihuotai.Job("B", "题/二", 1)) != pid  # 清洗之后长得一样的两道题


def test_the_same_snapshot_always_makes_the_same_archive(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name / "src").mkdir(parents=True)
        (tmp_path / name / "src" / "m.py").write_text("x = 1\n")
        (tmp_path / name / "README").write_text("说明\n")
    one = shihuotai.archive(tmp_path / "a")
    time.sleep(1.1)
    (tmp_path / "b" / "src" / "m.py").touch()
    assert one == shihuotai.archive(tmp_path / "b") and len(one) > 50
    (tmp_path / "b" / "README").write_text("改过\n")
    assert shihuotai.archive(tmp_path / "b") != one


# ---------------------------------------------------------------- 一条命令跑完


def test_one_command_runs_a_planless_batch_to_attempts_and_closes_the_header(tmp_path, inst, capsys):
    fake = inst(delay=0.15)
    bdir, qfile, cfg = register(tmp_path)
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec)) == 0
    rows = read_json(bdir / "runs.json")
    assert len(rows) == 3 * 2 * 2 == len(fake.opened) and {r["state"] for r in rows} == {"delivered"}
    assert 1 < fake.peak <= 4  # 并行，至多批次头里登记的 4 路
    atts = tici.load_all(bdir)
    assert len(atts) == 12 and {a.status for a in atts} == {"finished"} and {a.gongfa for a in atts} == {"gg"}
    assert {a.arm for a in atts} == {"B", "B2"} and all(a.models_seen == [MODEL] and a.answer for a in atts)
    assert read_json(bdir / "batch.json")["end"]["commit"]  # 跑完记了结束
    one = fake.opened[rows[0]["pid"]]["body"]
    assert one["goal"]["statement"] == QDOC["questions"][0]["text"]  # 题面原样，不添任何提示
    assert one["budget"]["usd_milli"] == 20_000
    intake = next(
        json.loads(fake.blobs[a["hash"]])
        for a in fake.artifacts.values()
        if a.get("media_type") == shihuotai.INTAKE_MEDIA
    )
    assert intake["mode"] == "dry_run" and intake["sources"][0]["via"] == "upload"
    assert "跑完 12/12 个题次" in capsys.readouterr().out
    assert (
        shihuotai.main(["run", "--batch", str(bdir), "--questions", str(qfile), "--config", str(cfg)]) == 2
    )  # 记过结束了


def test_a_run_past_the_watchdog_is_recorded_as_such_and_hands_over_nothing(tmp_path, inst):
    stuck = shihuotai.pid_of("B", shihuotai.Job("B2", "q1", 2))
    fake = inst(deliver=lambda pid: pid != stuck)
    bdir, qfile, cfg = register(tmp_path, n=1)
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="0.3")) == 0
    by = {(a.arm, a.rep): a for a in tici.load_all(bdir)}
    assert by[("B2", 2)].status == "watchdog" and by[("B2", 2)].answer is None
    assert {a.status for k, a in by.items() if k != ("B2", 2)} == {"finished"}
    # 到了时限：实例上的那道题被关掉（人的令牌、理由写明、幂等键按题号定），并核实了它的会话停了
    assert set(fake.closed) == {stuck} and fake.closed[stuck]["reason"] == "shihuotai:watchdog"
    assert fake.closed[stuck]["idem"] == f"stop-{stuck}"
    st = by[("B2", 2)].stop
    assert (st["why"], st["result"], st["failure"], st["late_delivery"]) == ("watchdog", "stopped", None, False)
    assert st["cost_is_floor"] is False and st["asked"].endswith("Z") and st["seconds"] >= 0
    assert st["refused"] is None and st["closed_by"]["actor"] == "human:human"  # 谁关的、什么时候关的
    assert st["closed_by"]["reason"] == "shihuotai:watchdog" and st["closed_by"]["at"].endswith("Z")
    # 开题写给实例的墙钟是时限的兜底：时限除以实例的软线（余量在这里设成了 0），记在批次头里
    assert {o["body"]["budget"]["wall_s"] for o in fake.opened.values()} == {shihuotai.wall_for(0.3)} == {1}
    assert read_json(bdir / "batch.json")["run_settings"]["wall_s"] == 1 and st["wall_at"].endswith("Z")
    (row,) = read_json(bdir / "stops.json")
    assert (row["key"], row["pid"], row["instance"], row["result"]) == ("B2/q1/2", stuck, fake.url, "stopped")
    assert next(r for r in read_json(bdir / "runs.json") if r["key"] == "B2/q1/2")["stop"]["result"] == "stopped"
    # 没到时限就交付的题次没有这一栏
    assert "stop" not in read_json(bdir / "attempts" / "B" / "q1" / "1" / "attempt.json")
    assert all(a.stop is None for k, a in by.items() if k != ("B2", 2))


def test_which_leases_are_still_out_is_read_off_the_events():
    lease = lambda seq: {"seq": seq, "kind": "lease", "body": {}}  # noqa: E731
    end = lambda kind, lid: {"seq": 99, "kind": kind, "body": {"lease": lid}}  # noqa: E731
    assert shihuotai.in_flight([]) == []
    assert shihuotai.in_flight([lease(3), lease(7)]) == ["l_3", "l_7"]
    assert shihuotai.in_flight([lease(3), lease(7), end("release", "l_3")]) == ["l_7"]
    assert shihuotai.in_flight([lease(3), end("expire_lease", "l_3"), {"seq": 5, "kind": "cost", "body": {}}]) == []


@pytest.mark.parametrize(
    ("on_close", "failure", "said"),
    [
        ("down", "unreachable", "实例不应答或回的不对"),
        ("refuse", "refused", "关题被拒：{"),
        ("stuck", "still_running", "仍有在途的租约 ['l_3']"),
    ],
)
def test_a_run_that_cannot_be_stopped_is_marked_and_the_trial_goes_on(
    tmp_path, inst, monkeypatch, capsys, on_close, failure, said
):
    """三种停失败：试火台不中止，题次照样记「看门狗」，写明停失败与原因，花费标成下限，屏幕上请人去手工停。
    这里实例的墙钟不关题（假实例的哮天犬没在跑），被拒的那一种才会落成停失败。"""
    monkeypatch.setattr(shihuotai, "STOP_WAIT_S", 0.2)
    stuck = shihuotai.pid_of("B", shihuotai.Job("B2", "q1", 2))
    fake = inst(deliver=lambda pid: pid != stuck, on_close=on_close, wall_close=False)
    bdir, qfile, cfg = register(tmp_path, n=1)
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="0.3")) == 0
    by = {(a.arm, a.rep): a for a in tici.load_all(bdir)}
    a = by[("B2", 2)]
    assert a.status == "watchdog" and a.answer is None and len(by) == 4  # 别的题次照常跑完
    assert (a.stop["result"], a.stop["failure"], a.stop["cost_is_floor"]) == ("failed", failure, True)
    assert said in a.stop["detail"] and a.cost_usd_milli > 0  # 花费照读到的数记，是下限
    assert read_json(bdir / "batch.json")["end"] is not None and not (bdir / "aborted.json").exists()
    out = capsys.readouterr()
    assert f"停失败：B2/q1/2（实例 {fake.url}，题号 {stuck}）" in out.err and "手工停" in out.err
    assert "到时限去停的题次 1 个" in out.out and "停失败 1 个" in out.out and stuck in out.out


def test_what_is_handed_over_after_the_time_limit_is_not_taken_but_is_noted(tmp_path, inst):
    """时限已到、关题之前恰好落了一次交付：不收，题次仍是「看门狗」，记一笔 late_delivery。关题之后实例拒收的
    交付不进事件，这一栏量不到它们。"""
    fake = inst(delay=0.25, linger=0.4)
    bdir, qfile, cfg = register(tmp_path, arms={"B": ENGINE_ARMS["B"]}, n=1, runs_per_question=1)
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="0.1")) == 0
    (a,) = tici.load_all(bdir)
    assert a.status == "watchdog" and a.answer is None and not (bdir / "attempts/B/q1/1/answer.md").exists()
    assert a.stop["late_delivery"] is True and a.stop["result"] == "stopped"


def test_a_close_the_instance_refuses_is_followed_until_the_instance_closes_it_at_its_wall(tmp_path, inst, capsys):
    """四顾清单非空的题人关不掉：被拒之后接着核实，实例的哮天犬到墙钟关了题、会话停了，记「停住」，写明谁关的。
    无人值守也停得住；花费是确数，不是下限。"""
    stuck = shihuotai.pid_of("B", shihuotai.Job("B2", "q1", 2))
    fake = inst(deliver=lambda pid: pid != stuck, on_close="refuse")
    bdir, qfile, cfg = register(tmp_path, n=1)
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="0.3")) == 0
    a = next(x for x in tici.load_all(bdir) if (x.arm, x.rep) == ("B2", 2))
    assert a.status == "watchdog" and fake.refusals >= 1
    st = a.stop
    assert (st["result"], st["failure"], st["cost_is_floor"]) == ("stopped", None, False)
    assert "四顾清单非空" in st["refused"]  # 被拒的原话留着
    assert (st["closed_by"]["actor"], st["closed_by"]["reason"]) == ("watchdog:dog", "wall_s")
    assert "停失败 0 个" in capsys.readouterr().out
    rows = read_json(bdir / "stops.json")  # 汇总里「由实例的墙钟关掉的」那一行数的就是这样的一条
    assert [(r["why"], r["result"], r["refused"] is not None) for r in rows] == [("watchdog", "stopped", True)]


def test_a_run_that_delivers_after_a_refused_close_and_waits_for_people_counts_as_stopped(
    tmp_path, inst, monkeypatch, capsys
):
    """关题被拒，会话随后交付、租约释放，题在实例上等人：不再跑、不再花钱，算停住（交付后等人），不算停失败，
    不打印「还在花钱」；回答照样不收，花费是确数。汇总与屏幕上报出这道题，要人去关。"""
    monkeypatch.setattr(shihuotai, "STOP_SETTLE_S", 0.1)
    stuck = shihuotai.pid_of("B", shihuotai.Job("B2", "q1", 2))
    fake = inst(on_close="refuse", wall_close=False)
    fake.deliver = lambda pid: pid != stuck or fake.refusals > 0  # 被拒之后才交付
    bdir, qfile, cfg = register(tmp_path, n=1)
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="0.3")) == 0
    a = next(x for x in tici.load_all(bdir) if (x.arm, x.rep) == ("B2", 2))
    assert a.status == "watchdog" and a.answer is None and stuck not in fake.closed
    st = a.stop
    assert (st["result"], st["ended"], st["failure"], st["cost_is_floor"]) == (
        "stopped",
        "delivered_waiting",
        None,
        False,
    )
    assert st["late_delivery"] is True and "四顾清单非空" in st["refused"] and st["closed_by"] is None
    out = capsys.readouterr()
    assert "停失败" not in out.err and "还在花钱" not in out.err and "停失败 0 个" in out.out
    assert "交付后在实例上等人的题 1 道" in out.out and stuck in out.out
    stops = read_json(bdir / "stops.json")
    assert huizong.still_failed(stops) == [] and [x["pid"] for x in huizong.left_waiting(stops)] == [stuck]


def test_a_batch_whose_last_stop_ended_waiting_for_people_is_not_held_back(tmp_path, inst, monkeypatch):
    """中止时去停的题被拒、随后交付等人：接着跑不被挡，也不再去停它一遍。"""
    monkeypatch.setattr(shihuotai, "STOP_SETTLE_S", 0.1)
    slow = shihuotai.pid_of("B", shihuotai.Job("B2", "q1", 1))
    fake = inst(tokens=OVER, on_close="refuse", wall_close=False)
    fake.deliver = lambda pid: pid != slow or fake.refusals > 0
    bdir, qfile, cfg = register(tmp_path, n=1, parallel=2)
    with pytest.raises(Refused, match="总上限"):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, usd="0.001", total_usd="0.002", watchdog_s="30"))
    (row,) = [r for r in read_json(bdir / "stops.json") if r["pid"] == slow]
    assert (row["why"], row["result"], row["ended"]) == ("total-cap", "stopped", "delivered_waiting")
    refused = fake.refusals
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="30")) == 0
    assert fake.refusals == refused  # 没有再去停它
    assert len(tici.load_all(bdir)) == 4 and slow + "-s1" in fake.opened


def test_an_instance_whose_wall_cap_is_too_low_is_refused_at_the_first_problem(tmp_path, inst):
    """实例的单题墙钟硬顶比试火台要的墙钟低：开第一道题就拒，留着实例的原话，不截短墙钟，也不跑到一半才失败。"""
    fake = inst(wall_cap=30)
    bdir, qfile, cfg = register(tmp_path, n=1, parallel=1)
    want = shihuotai.wall_for(60)
    with pytest.raises(Refused, match=f"单题墙钟硬顶不够.*{want} 秒.*超过单题硬顶 30 秒"):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="60"))
    assert fake.opened == {} and not (bdir / "attempts").exists()


def test_a_reply_without_events_is_a_failed_stop_not_a_crash(tmp_path, inst, monkeypatch):
    """stop() 说好不抛：实例回 200 而正文没有 events 一栏，也记成一次停失败。"""
    fake = inst()
    home = shihuotai.Instance.parse(fake.spec)
    monkeypatch.setattr(shihuotai, "_http", lambda *a, **k: {"head": 3})
    st = shihuotai.stop(home, "p", "watchdog")
    assert (st["result"], st["failure"]) == ("failed", "unreachable") and "没有 events 一栏" in st["detail"]


def test_a_resumed_batch_first_rechecks_the_runs_that_could_not_be_stopped(tmp_path, inst, monkeypatch, capsys):
    """中止时停不住的题（这里关题被拒，实例的墙钟也还没到）记停失败，写明墙钟最晚什么时候关它。接着跑之前先核：
    仍停不住就不开新的题次，说清是哪道、在哪个实例上；停住了才接着跑。"""
    monkeypatch.setattr(shihuotai, "STOP_WAIT_S", 0.2)
    slow = shihuotai.pid_of("B", shihuotai.Job("B2", "q1", 1))
    fake = inst(tokens=OVER, deliver=lambda pid: pid != slow, on_close="refuse")
    bdir, qfile, cfg = register(tmp_path, n=1, parallel=2)
    with pytest.raises(Refused, match="总上限"):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, usd="0.001", total_usd="0.002", watchdog_s="30"))
    (row,) = [r for r in read_json(bdir / "stops.json") if r["pid"] == slow]
    assert (row["why"], row["result"], row["failure"]) == ("total-cap", "failed", "refused")
    assert f"实例的墙钟最晚在 {row['wall_at']} 关它" in row["detail"]
    opened = set(fake.opened)
    with pytest.raises(
        Refused, match=f"上一回停失败的题还停不住，不开新的题次：B2/q1/1（实例 {fake.url}，题号 {slow}）"
    ):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="30"))
    assert set(fake.opened) == opened  # 一道新题都没开
    # 人到实例上确认、关掉之后（这里改成实例收下关题），原样再跑：先核到它停住了，再接着跑
    fake.on_close, fake.deliver = "ok", lambda pid: True
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="30")) == 0
    rechecked = [r for r in read_json(bdir / "stops.json") if r["pid"] == slow]
    assert [(r["why"], r["result"]) for r in rechecked][-1] == ("recheck", "stopped")
    assert huizong.still_failed(read_json(bdir / "stops.json")) == [] and "停失败 0 个" in capsys.readouterr().out
    assert len(tici.load_all(bdir)) == 4 and slow + "-s1" in fake.opened


def test_stopping_a_run_that_is_already_closed_and_idle_does_nothing(tmp_path, inst):
    fake = inst(delay=0.0)
    home = shihuotai.Instance.parse(fake.spec)
    fake.open({"id": "p", "ops": [None, {"body": {"budget": {}}}]})
    first = shihuotai.stop(home, "p", "watchdog")
    assert first["result"] == "stopped" and first["late_delivery"] is True and fake.closed["p"]["idem"] == "stop-p"
    asked = dict(fake.closed["p"])
    again = shihuotai.stop(home, "p", "watchdog")
    assert again["result"] == "not_needed" and fake.closed["p"] == asked  # 已经关了、没有在途的：不再提交


def test_runs_in_flight_when_the_trial_is_aborted_are_stopped_too(tmp_path, inst):
    """总上限中止时还在跑的题次同样两步停掉；它们不出题次记录，接着跑时另开一道新题。"""
    slow = shihuotai.pid_of("B", shihuotai.Job("B2", "q1", 1))
    fake = inst(deliver=lambda pid: pid != slow, tokens=OVER)
    bdir, qfile, cfg = register(tmp_path, n=1, parallel=2)
    with pytest.raises(Refused, match="到了总上限 2"):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, usd="0.001", total_usd="0.002", watchdog_s="30"))
    assert fake.closed[slow]["reason"] == "shihuotai:total-cap"
    rows = [r for r in read_json(bdir / "stops.json") if r["pid"] == slow]
    assert [(r["key"], r["why"], r["result"]) for r in rows] == [("B2/q1/1", "total-cap", "stopped")]
    assert ("B2", 1) not in {(a.arm, a.rep) for a in tici.load_all(bdir)}  # 中止时在途的不出题次记录
    # 它花掉的钱照样进账：每题次折 4 毫美元，一笔收下、一笔中止时停掉
    entries = read_json(bdir / "ledger.json")["entries"]
    assert [(e["key"], e["kind"], e["cost_usd_milli"], e["floor"]) for e in entries] == [
        ("B/q1/1", "kept", 4, False),
        ("B2/q1/1", "halted", 4, False),
    ]
    # 原因消除之后原样再跑：被停掉的那道题已经关了，这个题次另开一道（题号带 -s1）
    fake.deliver = lambda pid: True
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="30")) == 0
    assert slow + "-s1" in fake.opened and len(tici.load_all(bdir)) == 4
    assert next(r for r in read_json(bdir / "runs.json") if r["key"] == "B2/q1/1")["pid"] == slow + "-s1"
    entries = read_json(bdir / "ledger.json")["entries"]  # 接着跑：上一回的两笔还在，新跑的三个各记一笔
    assert [e["kind"] for e in entries] == ["kept", "halted", "kept", "kept", "kept"]
    assert sum(e["cost_usd_milli"] for e in entries) == 20


def test_an_interrupt_by_hand_stops_what_is_running_before_leaving(tmp_path, inst, monkeypatch):
    fake = inst(deliver=lambda pid: False)
    bdir, qfile, cfg = register(tmp_path, n=1, parallel=2)
    real = shihuotai.Runner.one

    def one(self, job):
        if job.key == "B/q1/1":  # 排在最前面的那个：主线程正等着它
            while len(fake.opened) < 1:  # 等另一个题次真的开出来再按中止
                time.sleep(0.01)
            raise KeyboardInterrupt
        return real(self, job)

    monkeypatch.setattr(shihuotai.Runner, "one", one)
    with pytest.raises(Refused, match="人按了中止"):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, watchdog_s="30"))
    # 按下中止那一刻已经开出来的题（一道或两道，看另一路抢没抢到下一个），都被停掉了
    assert fake.opened and set(fake.closed) == set(fake.opened)
    assert {c["reason"] for c in fake.closed.values()} == {"shihuotai:interrupt"}
    assert {(r["why"], r["result"]) for r in read_json(bdir / "stops.json")} == {("interrupt", "stopped")}
    assert tici.load_all(bdir) == []


def test_a_run_that_reads_back_another_model_is_voided_and_rerun_once(tmp_path, inst):
    first = shihuotai.pid_of("B", shihuotai.Job("B", "q1", 1))
    fake = inst(model=lambda pid: "别的模型" if pid == first else MODEL)
    bdir, qfile, cfg = register(tmp_path, n=1)
    with pytest.raises(Refused):  # 价表里没有那个模型：折算拒绝，试火中止
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec))

    fake = inst("home2", model=lambda pid: "deepseek-v4-pro" if pid == first else MODEL)
    bdir, qfile, cfg = register(tmp_path, name="c", n=1)
    first = shihuotai.pid_of("C", shihuotai.Job("B", "q1", 1))
    fake.model = lambda pid: "deepseek-v4-pro" if pid == first else MODEL
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec)) == 0
    row = next(r for r in read_json(bdir / "runs.json") if r["key"] == "B/q1/1")
    assert row["pid"] == first + "-r2" and row["voided"] == [{"pid": first, "models_seen": ["deepseek-v4-pro"]}]
    assert {a.models_seen[0] for a in tici.load_all(bdir)} == {MODEL}
    # 作废的那一次花掉的钱照样进试火的账（1000×1.32 + 100×3.96 百万分之一美元 → 2 毫美元）
    led = read_json(bdir / "ledger.json")
    (voided,) = [e for e in led["entries"] if e["kind"] == "voided"]
    assert (voided["key"], voided["pid"], voided["cost_usd_milli"]) == ("B/q1/1", first, 2)
    assert sum(e["kind"] == "kept" for e in led["entries"]) == 4 and led["total_usd_milli"] is None


def test_an_arm_whose_model_is_wrong_every_time_stops_the_whole_trial(tmp_path, inst):
    fake = inst(model=lambda pid: "deepseek-v4-pro" if "-b2-" in pid else MODEL)
    bdir, qfile, cfg = register(tmp_path)
    with pytest.raises(Refused, match="整条臂不符"):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec))
    assert "整条臂不符" in read_json(bdir / "aborted.json")["why"]
    assert read_json(bdir / "batch.json")["end"] is None and len(fake.opened) < 12  # 没有记结束；排着队的没有再开
    # 原因消除之后原样再跑：跑完的不重跑
    done = {r["pid"] for r in read_json(bdir / "runs.json")}
    fresh = inst("home2")
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fresh.spec)) == 0
    assert not done & set(fresh.opened) and len(read_json(bdir / "runs.json")) == 12
    assert not (bdir / "aborted.json").exists()


def test_reaching_the_total_cap_stops_new_runs_and_leaves_the_trial_unjudged(tmp_path, inst):
    """带计划的批次：每题次折 1 毫美元、上限 1、总上限 2：开第三个之前账上放不下（已花 2 加这一个的上限 1），
    一道新题都不开。计划的总上限连一个题次的上限都放不下的，开跑之前就拒。"""
    fake = inst(cost=7)
    tight = {"per_question_usd_milli": 3, "total_usd_milli": 2}
    bdir, qfile, cfg = register(tmp_path, name="t", caps=tight, plan_hash="p" * 64, watchdog_s=30.0)
    with pytest.raises(Refused, match="计划的总上限 2 毫美元连一个题次的上限 3 毫美元都放不下"):
        shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec))
    caps = {"per_question_usd_milli": 1, "total_usd_milli": 2}
    bdir, qfile, cfg = register(tmp_path, caps=caps, plan_hash="p" * 64, watchdog_s=30.0, parallel=1)
    with pytest.raises(Refused, match="账上放不下下一个题次：已花 2、在途的预留 0、这一个的上限 1"):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec))
    assert len(fake.opened) == 2 and read_json(bdir / "batch.json")["end"] is None
    assert next(iter(fake.opened.values()))["body"]["budget"]["usd_milli"] == 1  # 每题上限用计划里的
    for extra in ({"usd": "5"}, {"watchdog_s": "9"}, {"total_usd": "9"}):  # 计划里有的不另给
        with pytest.raises(Refused, match="不另给"):
            shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec, **extra))


def test_a_run_that_does_not_fit_waits_for_the_runs_in_flight_instead_of_stopping_them(tmp_path, inst):
    """带计划的批次，每题次上限 2、总上限 5、两路并行、每题次折 1 毫美元：账上放不下时有在途的就等它们记了账
    再试，不去停它们；没有在途的仍放不下才中止。花费合计不超过总上限，中止时一道在途的题都没有要停。"""
    fake = inst(delay=0.2)
    caps = {"per_question_usd_milli": 2, "total_usd_milli": 5}
    bdir, qfile, cfg = register(tmp_path, n=2, parallel=2, caps=caps, plan_hash="p" * 64, watchdog_s=30.0)
    with pytest.raises(Refused, match="账上放不下下一个题次：已花 4、在途的预留 0、这一个的上限 2"):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec))
    led = read_json(bdir / "ledger.json")
    assert led["total_usd_milli"] == 5 and [e["kind"] for e in led["entries"]] == ["kept"] * 4
    assert len(fake.opened) == 4 and fake.closed == {} and not (bdir / "stops.json").exists()


def test_a_batch_from_before_the_ledger_resumes_with_what_it_had_kept(tmp_path, inst):
    """K2b-2 之前跑了一半的批次没有 `ledger.json`：接着跑时账从 `runs.json` 里收下的题次起。"""
    fake = inst()
    bdir, qfile, cfg = register(tmp_path, n=1, parallel=1)
    runner = shihuotai.Runner(shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec)), jiage.load())
    runner.run([shihuotai.Job("B", "q1", 1)], 1)
    (bdir / "ledger.json").unlink()
    again = shihuotai.Runner(shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec)), jiage.load())
    assert again.spent == 1 and again.ledger.entries[0]["kind"] == "kept"
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec)) == 0
    assert [e["kind"] for e in read_json(bdir / "ledger.json")["entries"]] == ["kept"] * 4


def test_a_planless_batch_can_be_given_a_total_too(tmp_path, inst):
    """没有计划的批次（起点轮）也可以给一个总额：到了就不再开新的题次，批次不记结束。"""
    fake = inst(cost=7)
    bdir, qfile, cfg = register(tmp_path, parallel=1)
    assert shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec)).total_cap is None  # 不给就没有总额
    with pytest.raises(Refused, match="正数"):
        shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec, total_usd="0"))
    # 没有计划的批次每题次的上限是占位的（缺省 20 美元）：不按它预留，总额照旧是「花到了就不再开新的题次」
    with pytest.raises(Refused, match="到了总上限 2"):
        shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, total_usd="0.002"))
    assert len(fake.opened) == 2 and read_json(bdir / "batch.json")["end"] is None
    assert "总上限" in read_json(bdir / "aborted.json")["why"]
    assert [e["kind"] for e in read_json(bdir / "ledger.json")["entries"]] == ["kept", "kept"]  # 账照记


# ---------------------------------------------------------------- 跑之前核对


def test_everything_knowable_is_checked_before_any_run(tmp_path, inst):
    fake = inst()
    bdir, qfile, cfg = register(tmp_path)
    ok = args(bdir, qfile, cfg, instance=fake.spec)
    assert shihuotai.preflight(ok).run_arms == ["B", "B2"]

    def refused(match, **kw):
        with pytest.raises(Refused, match=match):
            shihuotai.preflight(args(bdir, qfile, cfg, **{"instance": fake.spec, **kw}))
        assert not fake.opened  # 一道题都没有开

    refused("没有去处", instance=None)
    refused("令牌文件", instance=f"{fake.url},{tmp_path / '不在'}")
    refused("不在批次头登记的臂里", arm=["F=" + fake.spec])
    refused("只取", mode="别的")
    refused("连不上", instance=f"http://127.0.0.1:9,{fake.home}")
    refused("臂要在批次头里", reuse=["F=/x@gg"])
    other = tmp_path / "other.json"
    write_json(other, {**QDOC, "questions": QDOC["questions"][:2]})
    with pytest.raises(Refused, match="摘要或题数"):
        shihuotai.preflight(args(bdir, other, cfg, instance=fake.spec))
    gone = tmp_path / "gone.json"
    write_json(gone, {**QDOC, "questions": [{**QDOC["questions"][0], "snapshot": "不在的目录"}]})
    b2, _, _ = register(tmp_path, name="d", n=1, question_set={"code": "SET-A", "source": "手出"})
    with pytest.raises(Refused, match="快照目录不在"):
        shihuotai.preflight(args(b2, gone, cfg, instance=fake.spec))
    with pytest.raises(Refused, match="没有批次头"):
        shihuotai.preflight(args(tmp_path / "空", qfile, cfg, instance=fake.spec))


# ---------------------------------------------------------------- 复用


def test_an_arm_is_reused_only_when_gongfa_set_and_model_all_match(tmp_path, inst):
    fake = inst()
    src, qfile, cfg = register(tmp_path, name="src")
    assert shihuotai.run(args(src, qfile, cfg, instance=fake.spec)) == 0
    bdir, _, _ = register(tmp_path, name="next")
    spec = f"B2={src}@gg"
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, reuse=[spec])) == 0
    head = read_json(bdir / "batch.json")
    assert head["reused"] == [{"arm": "B2", "from": "SRC", "matched": "gg"}]  # 写明来源批次
    atts = tici.load_all(bdir)
    assert len(atts) == 12 and len([r for r in read_json(bdir / "runs.json") if r["arm"] == "B2"]) == 0
    assert sum(1 for p in fake.opened if p.startswith("next-")) == 6  # 复用的那条臂没有再跑

    def refused(match, name, spec=spec, **over):
        b, _, _ = register(tmp_path, name=name, **over)
        with pytest.raises(Refused, match=match):
            shihuotai.preflight(args(b, qfile, cfg, instance=fake.spec, reuse=[spec]))

    refused("功法摘要是", "g1", spec=f"B2={src}@另一个摘要")
    refused("模型或版本标识", "g2", arms={**ENGINE_ARMS, "B2": {**ENGINE_ARMS["B2"], "version": "2"}})
    refused("没有批次头", "g3", spec=f"B2={tmp_path / '不在'}@gg")
    head = read_json(src / "batch.json")
    write_json(src / "batch.json", {**head, "question_set": {**head["question_set"], "digest": "d" * 64}})
    refused("题集摘要不同", "g4")


def test_only_a_canary_batch_may_reuse_an_arm_under_another_name(tmp_path, inst):
    """安慰剂的合火复用同火对照，封顶的原形臂拿本火充当：换一个臂名来复用，只许金丝雀的批次这样做。"""
    fake = inst()
    src, qfile, cfg = register(tmp_path, name="src")
    assert shihuotai.run(args(src, qfile, cfg, instance=fake.spec)) == 0
    arms = {
        "B": ENGINE_ARMS["B"],
        "F": {**ENGINE_ARMS["B"], "role": "hehuo"},
        "A0": {**ENGINE_ARMS["B"], "role": "yuanxing"},
    }
    two = {n: arms[n] for n in ("B", "F")}  # 原形臂在登记之后补进批次头：登记时的核对另有测试
    plain, _, _ = register(tmp_path, name="plain", arms=two)
    write_json(plain / "batch.json", {**read_json(plain / "batch.json"), "arms": arms})
    spec = [f"F:B2={src}@gg", f"A0:B={src}@gg"]
    with pytest.raises(Refused, match="只许金丝雀的批次"):
        shihuotai.preflight(args(plain, qfile, cfg, instance=fake.spec, reuse=spec))
    bdir, _, _ = register(tmp_path, name="bird", arms=two, canary=True, yuanxing={"stand_in": True})
    write_json(bdir / "batch.json", {**read_json(bdir / "batch.json"), "arms": arms})
    with pytest.raises(Refused, match="替身"):  # 拿本火充当的原形臂只能复用，不经适配去跑
        shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec, reuse=spec[:1], yuanxing="yx.json"))
    with pytest.raises(Refused, match="没有登记 不在 臂"):
        shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec, reuse=[f"F:不在={src}@gg", spec[1]]))
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, reuse=spec)) == 0
    head = read_json(bdir / "batch.json")
    assert head["reused"] == [
        {"arm": "A0", "from": "SRC", "matched": "gg", "source_arm": "B"},
        {"arm": "F", "from": "SRC", "matched": "gg", "source_arm": "B2"},
    ]
    by = {}
    for a in tici.load_all(bdir):
        by.setdefault(a.arm, []).append(a)
    assert {k: len(v) for k, v in by.items()} == {"A0": 6, "B": 6, "F": 6}  # 搬过来的题次记录换成了这一批的臂名
    assert sum(1 for p in fake.opened if p.startswith("bird-")) == 6  # 只有本火真的跑了


def test_only_a_canary_batch_may_squeeze_one_arm_s_budget(tmp_path, inst):
    """封顶那一只的限制：合火臂每个题次的预算单独压低，别的臂照旧。只许金丝雀的批次这样做。"""
    fake = inst()
    arms = {"B": ENGINE_ARMS["B"], "F": {**ENGINE_ARMS["B"], "role": "hehuo"}}
    plain, qfile, cfg = register(tmp_path, name="plain", arms=arms)
    with pytest.raises(Refused, match="只许金丝雀的批次"):
        shihuotai.preflight(args(plain, qfile, cfg, instance=fake.spec, limit_usd=["F=0.5"]))
    bdir, _, _ = register(tmp_path, name="bird", arms=arms, canary=True)
    for spec, words in (("不在=0.5", "不是这一批要跑的"), ("F=0", "低于"), ("F=20", "低于")):
        with pytest.raises(Refused, match=words):
            shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec, limit_usd=[spec]))
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, limit_usd=["F=0.5"])) == 0
    budgets = {
        p.split("-")[1]: o["body"]["budget"]["usd_milli"] for p, o in fake.opened.items() if p.startswith("bird")
    }
    assert budgets == {"b": 20_000, "f": 500}
    kept = read_json(bdir / "batch.json")["run_settings"]  # 这一轮怎么摆的记在批次头里，以后照着复现
    assert kept["limits_usd_milli"] == {"F": 500} and kept["mode"] == "dry_run"
    assert set(kept["instances"]) == {"B", "F"} and kept["instances"]["F"]["url"] == fake.spec.split(",")[0]


# ---------------------------------------------------------------- 原形臂


A0 = {**ENGINE_ARMS["B"], "role": "yuanxing", "version": "m-20261101", "what": "经原形适配 yx-0123456789abcdef 起"}


def yx_record(task="yx-abc", status="ok", model="m-20261101") -> dict:
    call = {"model": model, "tokens_in": 1000, "tokens_cached": 0, "tokens_out": 100, "usd_milli": 1}
    return {
        "task": task,
        "status": status,
        "calls": [call, call],
        "seconds": 12.5,
        "cost_usd_milli": 2,
        "log_head": "h" * 64,
        "adapter": {"id": "yx-0123456789abcdef"},
        "program": {"argv0": "某个程序", "version": "9.9.9", "stand_in": False},
    }


def test_a_prototype_record_becomes_an_attempt_like_any_other_arm():
    prices = {
        "version": "t1",
        "models": {"m-20261101": {"input": 2.0, "output": 10.0, "cache_read": 0.1, "cache_write": 2.5}},
    }
    a = tici.from_yuanxing(yx_record(), "回答\n", arm="A0", question="q1", rep=1, prices=prices)
    assert a.status == "finished" and a.answer == "回答\n" and a.models_seen == ["m-20261101"]
    assert a.usage == {"input": 2000, "cached_input": 0, "output": 200, "calls": 2}
    assert a.cost_usd_milli == 6 and a.booked_usd_milli == 2 and a.elapsed_s == 12.5 and a.gongfa is None
    assert a.own["program"]["version"] == "9.9.9" and a.own["task"] == "yx-abc" and a.own["log_head"] == "h" * 64
    for status, want in (("timeout", "watchdog"), ("no_answer", "other"), ("failed", "other")):
        got = tici.from_yuanxing(yx_record(status=status), "迟到的回答", arm="A0", question="q1", rep=1, prices=prices)
        assert got.status == want and got.answer is None  # 没跑成的不交回答
    none = {**yx_record(status="failed"), "calls": []}
    assert tici.from_yuanxing(none, None, arm="A0", question="q1", rep=1, prices=prices).status == "model_failure"


def test_the_prototype_arm_goes_through_the_adapter_in_its_own_process(tmp_path, inst, monkeypatch):
    fake = inst()
    smoke = {"smoke": "s" * 64, "adapter": "yx-0123456789abcdef", "program_version": "9.9.9", "model": MODEL}
    arms = {"B": ENGINE_ARMS["B"], "A0": {**A0, "version": MODEL}}
    bdir, qfile, cfg = register(tmp_path, arms={"B": ENGINE_ARMS["B"]}, n=1)
    write_json(bdir / "batch.json", {**read_json(bdir / "batch.json"), "arms": arms})
    settings = tmp_path / "yx.json"
    write_json(settings, {"image": "某个镜像", "upstream": "https://上游", "key_env": "KEY_ENV"})
    with pytest.raises(Refused, match="--yuanxing"):
        shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec))
    with pytest.raises(Refused, match="冒烟记录摘要"):  # 登记时没有核过冒烟记录的批次不跑原形臂
        shihuotai.preflight(args(bdir, qfile, cfg, instance=fake.spec, yuanxing=str(settings)))
    write_json(bdir / "batch.json", {**read_json(bdir / "batch.json"), "yuanxing": smoke})
    seen = []

    def stand_in(argv, out, watchdog_s):
        seen.append(argv)
        rec = yx_record(task=f"yx-{len(seen)}", model=MODEL)
        (out / rec["task"]).mkdir(parents=True)
        (out / rec["task"] / "answer.md").write_text("原形的回答\n", encoding="utf-8")
        return rec

    monkeypatch.setattr(shihuotai, "run_yuanxing", stand_in)
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, yuanxing=str(settings))) == 0
    by = {(a.arm, a.rep): a for a in tici.load_all(bdir)}
    assert (
        len(by) == 4 and by[("A0", 1)].answer == "原形的回答\n" and by[("A0", 2)].own["program"]["version"] == "9.9.9"
    )
    argv = seen[0]
    assert argv[1:4] == ["-m", "paoding_eval.yuanxing", "run"] and argv[argv.index("--model") + 1] == MODEL
    assert argv[argv.index("--image") + 1] == "某个镜像" and argv[argv.index("--key-env") + 1] == "KEY_ENV"
    assert Path(argv[argv.index("--question-file") + 1]).read_text("utf-8") == QDOC["questions"][0]["text"]
    assert argv[argv.index("--snapshot") + 1] == str(CANARY / "snapshot")
    rows = {r["key"]: r for r in read_json(bdir / "runs.json")}
    assert rows["A0/q1/1"]["pid"].startswith("yx-") and rows["A0/q1/1"]["log_head"] == "h" * 64
    assert not (bdir / "stops.json").exists() and by[("A0", 1)].stop is None


def test_a_prototype_run_past_its_time_limit_gets_the_same_record(tmp_path, inst, monkeypatch):
    """原形臂不在实例上：到时限由适配结束它自己起的进程，题次记录里补上同样的一栏。"""
    fake = inst()
    smoke = {"smoke": "s" * 64, "adapter": "yx-0123456789abcdef", "program_version": "9.9.9", "model": MODEL}
    arms = {"A0": {**A0, "version": MODEL}}
    bdir, qfile, cfg = register(tmp_path, arms={"B": ENGINE_ARMS["B"]}, n=1, runs_per_question=1)
    write_json(bdir / "batch.json", {**read_json(bdir / "batch.json"), "arms": arms, "yuanxing": smoke})
    settings = tmp_path / "yx.json"
    write_json(settings, {"image": "某个镜像", "upstream": "https://上游", "key_env": "KEY_ENV"})
    monkeypatch.setattr(shihuotai, "run_yuanxing", lambda *a: yx_record(status="timeout", model=MODEL))
    assert shihuotai.run(args(bdir, qfile, cfg, instance=fake.spec, yuanxing=str(settings))) == 0
    (a,) = tici.load_all(bdir)
    assert a.status == "watchdog" and (a.stop["why"], a.stop["result"], a.stop["asked"]) == (
        "watchdog",
        "stopped",
        None,
    )
    assert [r["instance"] for r in read_json(bdir / "stops.json")] == ["原形适配"] and fake.closed == {}


# ---------------------------------------------------------------- 试火记录


RECORD_KEYS = ("plan_hash", "purpose", "status", "arms", "questions", "judge", "items", "readings", "cost")


def test_the_trial_record_is_rebuilt_from_what_is_on_disk(tmp_path):
    plan = {"questions": {"set": "SET-A"}, "别的": "栏"}
    bdir = tmp_path / "batch"
    judge = {"model": "judge-model", "version": "7", "prompts": "p1", "sample": 3, "seconds_per_item": 60}
    head = {
        "id": "T-1",
        "purpose": "判定",
        "plan_hash": sha(plan),
        "judge": judge,
        "question_set": {"code": "SET-A", "digest": "d" * 64, "count": 1},
        "runs_per_question": 2,
        "arms": {n: ENGINE_ARMS[n] for n in ("B", "B2")},
        "caps": {"per_question_usd_milli": 60, "total_usd_milli": 1000},
        "end": {"commit": "c"},
        "reused": [{"arm": "B2", "from": "S0-1", "matched": "gggggggg"}],
    }
    write_json(bdir / "batch.json", head)
    index = []
    for arm, rep, cost, ok in (("B", 1, 50, True), ("B", 2, 70, True), ("B2", 1, 50, False), ("B2", 2, 50, None)):
        a = attempt(arm, "q1", rep, "回答", cost_usd_milli=cost, models_seen=[MODEL])
        tici.save(bdir, a)
        blind = f"blind-{arm}-{rep}" if ok is not None else None
        index.append({"arm": arm, "question": "q1", "rep": rep, "blind": blind})
        if blind:
            write_json(bdir / "verdicts" / f"{blind}.json", {"answered": True, "true": ok})
    write_json(bdir / "index.json", index)
    write_json(bdir / "runs.json", [{"key": "B/q1/1", "pid": "t-1-b-q1-1", "log_head": "h1"}])
    doc = shihuotai.build_record(bdir, tmp_path / "q.json", plan)
    assert tuple(k for k in doc if k not in ("reuse", "bench")) == RECORD_KEYS and doc["status"] == "complete"
    assert re.fullmatch(r"st-[0-9a-f]{16}", doc["bench"]) and doc["readings"] == {}  # 没有点名的维不进记录
    dims = {"过线的题次数": "passed", "每题次花费": "cost_median", "没跑完的": "unfinished", "用时": "seconds_median"}
    more = shihuotai.build_record(bdir, tmp_path / "q.json", plan, dims)["readings"]
    assert more["过线的题次数"] == {"B": 1, "B2": 0} and more["每题次花费"] == {"B": 60, "B2": 50}
    assert more["没跑完的"] == {"B": 0, "B2": 0} and set(more["用时"]) == {"B", "B2"}
    with pytest.raises(Refused, match="试火台不会算"):
        shihuotai.build_record(bdir, tmp_path / "q.json", plan, {"某一维": "不认识的统计"})
    passed = {(i["arm"], i["run"]): i["passed"] for i in doc["items"]}
    # 判对并在每题上限内才过；超过上限的、被否定的、没有判过的都不过
    assert passed == {("B", 1): True, ("B", 2): False, ("B2", 1): False, ("B2", 2): False}
    assert doc["cost"] == {"total_usd_milli": 220} and doc["reuse"] == head["reused"]
    assert doc["arms"]["B"] == {"model": MODEL, "version": "1", "digest": "gggggggg"}
    assert doc["items"][0]["task"] == "t-1-b-q1-1" and doc["items"][0]["log_head"] == "h1"
    assert doc["judge"] == {"model": "judge-model", "version": "7", "prompts": "p1"}
    with pytest.raises(Refused, match="计划哈希"):
        shihuotai.build_record(bdir, tmp_path / "q.json", {**plan, "改过": 1})
    assert "note" not in doc
    stopped = {"why": "watchdog", "result": "failed", "failure": "still_running", "cost_is_floor": True}
    tici.save(bdir, attempt("B2", "q1", 2, None, status="watchdog", models_seen=[MODEL], stop=stopped))
    noted = shihuotai.build_record(bdir, tmp_path / "q.json", plan)  # 停失败的事写进已有的 note，不加栏
    assert "没有停住的题次 1 个（B2/q1/2）" in noted["note"] and "下限" in noted["note"]
    assert {k for k in noted if k not in ("reuse", "bench", "note")} == set(RECORD_KEYS)
    write_json(bdir / "aborted.json", {"why": "总上限"})
    assert shihuotai.build_record(bdir, tmp_path / "q.json", plan)["status"] == "aborted"
    (bdir / "aborted.json").unlink()
    # 有试火的账：另报这一批实际花掉的（复用来的 B2 不在账上）；记录里各题次的花费要就是账上的那一笔
    led = [
        {"key": "B/q1/1", "arm": "B", "pid": "x0", "kind": "voided", "cost_usd_milli": 9, "floor": False},
        {"key": "B/q1/1", "arm": "B", "pid": "x1", "kind": "kept", "cost_usd_milli": 50, "floor": False},
        {"key": "B/q1/2", "arm": "B", "pid": "x2", "kind": "kept", "cost_usd_milli": 70, "floor": False},
    ]
    write_json(bdir / "ledger.json", {"v": 1, "total_usd_milli": 1000, "entries": led})
    booked = shihuotai.build_record(bdir, tmp_path / "q.json", plan)["cost"]
    assert booked["total_usd_milli"] == 220 and booked["ledger"] == {
        "spent_usd_milli": 129,
        "kept_usd_milli": 120,
        "voided_usd_milli": 9,
        "halted_usd_milli": 0,
        "floor": 0,
    }
    write_json(bdir / "ledger.json", {"v": 1, "total_usd_milli": 1000, "entries": [{**led[2], "cost_usd_milli": 71}]})
    with pytest.raises(Refused, match="两处对不上"):
        shihuotai.build_record(bdir, tmp_path / "q.json", plan)
    (bdir / "ledger.json").unlink()
    write_json(bdir / "batch.json", {**head, "end": None})
    with pytest.raises(Refused, match="还没有记结束"):
        shihuotai.build_record(bdir, tmp_path / "q.json", plan)


def test_the_bench_version_follows_the_files_that_make_the_readings(tmp_path, monkeypatch):
    """金丝雀是对着某一版试火台判对的：出读数的文件一改，版本就变，原先的结果不再算数。"""
    before = shihuotai.bench_version()
    assert before == shihuotai.bench_version()
    for name in shihuotai.BENCH_FILES:
        (tmp_path / name).write_bytes((Path(shihuotai.__file__).parent / name).read_bytes())
    monkeypatch.setattr(shihuotai, "__file__", str(tmp_path / "shihuotai.py"))
    assert shihuotai.bench_version() == before
    (tmp_path / "huizong.py").write_text("# 改了一行\n", encoding="utf-8")
    assert shihuotai.bench_version() != before
