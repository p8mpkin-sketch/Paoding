"""adapter 测试台：真图服务（SQLite 临时文件）+ 本机假上游。不碰真密钥、真模型。"""

import hashlib
import json
from pathlib import Path

import pytest

from paoding_graph.contract import Config, GraphService, TokenRegistry

ROOT = Path(__file__).resolve().parents[1]
PRICES = ROOT / "config" / "prices.yaml"

CFG = Config(
    judges={
        "replay": {"version": "1", "grade": "decisive", "kind": "builtin", "max_cost": 0.01},
        "exact_match": {"version": "1", "grade": "decisive", "kind": "builtin", "max_cost": 0.0},
    },
    external_resources=frozenset(),
)


# 子任务与自动分派散火之前的那一版功法（存档原件；焚决 23 §5：r5 判输，h3.base、h2.sinan 散火回 @4，h1.solo@9）。
# 子任务、writeback、自动分派的代码留着，它们的测试在这一版上量。
PRE_CUT = "0e7fa437b4af0c3336b3acb0d58b74026a6f42abd9da3d975223edb8f98110e0"


# 计划那一批散火之前的那一版功法（存档原件；焚决 23 §5.4：r7 对照里关掉计划、截止感知、提交规矩不输，
# h1.solo 散火回 @4、h3.base 散火回 @3）。plan 工具、截止感知、提交规矩的代码与提示词留着，它们的测试在这一版上量。
PRE_R7 = "7d7897593352cd8433ed384789720edec03a28823743fa8c4849db7788aced75"


# 账即记忆那一件打开的那条臂（焚决 24 第 7 节；存档原件）：在 CARRY_ARM_BASE 那一版功法上，H3 的
# h3.base@3 换成炼档 004 的火组成员 h3.base@6（工具面多 checkpoint），H4 多 h4.carry@5（与 @4 只差参数 on 为真）。
# r10 判赢之后仓库的缺省功法换成了同样的火（24 第 7.4 节末；摘要不同，因为多了两条修订记录）；CARRY_ARM_BASE 就是
# 打开之前的那一版缺省，“关着时不变”的测试指回它量（carry_off）。实战里 r9、r10 经环境变量指到的是存档里这两份。
# 上一版的那条臂（h4.carry@3 = @2 置开，d9a226cc…）留在存档里不动。
CARRY_ARM = "4d23b8814dd196d86587efbdd5011b31e99b96c772e0eef3cef5510a5545d794"
CARRY_ARM_BASE = "83d725fb8d1e3ff3bfc5d61b0703f2f0e4a46eb271cda1c6dcc1fb83fa9186de"

# 按题限时也打开的那条臂（焚决 25 第 5 节；存档原件，仓库缺省不动）：在 CARRY_ARM 上只把 H2 的 h2.sinan@4 换成
# h2.sinan@6（与 @4 只差 broad_first 多一项 serial 为真）。
BOX_ARM = "68fa8358cffd9a507349adb5e6bad9e461631168641d07cc501791b93158c558"

# 多题并行打开的那条臂（焚决 26 QY6；存档原件，仓库缺省不动）：在 CARRY_ARM 上把 H1 的 h1.solo@4 换成 @10（多一层
# 钱池子任务的提示词）、H2 的 h2.sinan@4 换成 @7（多 parallel，开着）、H3 的 h3.base@6 换成 @7（主循环有 spawn，
# 子任务去掉交付、求助、再分、接续，多 writeback）。
PAR_ARM = "21f56eb2870d7f80f7a486d7b18ee2ec9536c8f0b26baacde94c6745d04b7490"

# 多题并行第二版的那条臂（焚决 27 第 7 节；存档原件）：在 PAR_ARM 上只把 H2 的 h2.sinan@7 换成 @8（parallel 多 probe、
# wrap_at：头一轮探路小份、深做才给大份，子任务花到一份的 wrap_at 叫它先写回）。
PAR2_ARM = "f3837a090c9682bf0a7cafaa4dbf08435e2e8b9cfb65492c92f61c7b456a04b3"
# 各记各的账也打开的那条臂（焚决 24 第 5.8 节；存档原件，仓库缺省不动）：在 PAR2_ARM 上把 H4 的 h4.carry@5 换成 @6
# （多 per_worker）、H3 的 h3.base@7 换成 @8（子任务那一层不再去掉 checkpoint）。
SIDES_ARM = "cf62cd8d7090ec1850c1698589ebeff827963918b5ba34db4ec02cf9f8482535"


def _on_archived(monkeypatch, tmp_path, dg: str):
    from paoding_fenjue.contract import GONGFA_ENV, at, gongfa

    v = at(dg)
    assert v is not None
    f = tmp_path / f"gongfa-{dg[:12]}.json"
    f.write_text(json.dumps({k: x for k, x in v.g.items() if k != "digest"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv(GONGFA_ENV, str(f))
    gongfa.cache_clear()
    yield
    monkeypatch.delenv(GONGFA_ENV, raising=False)
    gongfa.cache_clear()


@pytest.fixture
def pre_cut(monkeypatch, tmp_path):
    """此刻的功法换成散火之前的那一版：工具面上有 spawn，子任务会话有 writeback，编排是 h2.sinan@5。"""
    yield from _on_archived(monkeypatch, tmp_path, PRE_CUT)


@pytest.fixture
def carry_arm(monkeypatch, tmp_path):
    """此刻的功法换成打开账即记忆的那条臂（存档原件）：之后开的任务记下的就是它的摘要。"""
    yield from _on_archived(monkeypatch, tmp_path, CARRY_ARM)


@pytest.fixture
def carry_off(monkeypatch, tmp_path):
    """此刻的功法换成账即记忆打开之前的那一版缺省（存档原件）：关掉这一件就是指回它。
    那一版里 H3 是 h3.base@3，H4 没有 h4.carry。"""
    yield from _on_archived(monkeypatch, tmp_path, CARRY_ARM_BASE)


@pytest.fixture
def box_arm(monkeypatch, tmp_path):
    """此刻的功法换成账即记忆与按题限时都打开的那条臂（存档原件）。"""
    yield from _on_archived(monkeypatch, tmp_path, BOX_ARM)


@pytest.fixture
def par_arm(monkeypatch, tmp_path):
    """此刻的功法换成多题并行打开的那条臂（存档原件）。"""
    yield from _on_archived(monkeypatch, tmp_path, PAR_ARM)


@pytest.fixture
def par2_arm(monkeypatch, tmp_path):
    """此刻的功法换成多题并行第二版的那条臂（存档原件）。"""
    yield from _on_archived(monkeypatch, tmp_path, PAR2_ARM)


@pytest.fixture
def sides_arm(monkeypatch, tmp_path):
    """此刻的功法换成多题并行第二版加各记各的账的那条臂（存档原件）。"""
    yield from _on_archived(monkeypatch, tmp_path, SIDES_ARM)


@pytest.fixture
def pre_r7(monkeypatch, tmp_path):
    """此刻的功法换成计划那一批散火之前的那一版：工具面上有 plan，求解提示词是 h1.solo@9（计划进账、提交规矩）。"""
    yield from _on_archived(monkeypatch, tmp_path, PRE_R7)


def open_problem(svc, pid="p1", usd_milli=5000):
    st = b"statement " + pid.encode()
    return svc.submit(
        "tok-human",
        pid,
        f"open-{pid}",
        [
            {
                "op": "register_artifact",
                "body": {
                    "hash": hashlib.sha256(st).hexdigest(),
                    "size": len(st),
                    "media_type": "text/plain",
                    "class": "input",
                },
            },
            {
                "op": "open_problem",
                "body": {
                    "title": "t",
                    "origin": {"statement_ref": "$0", "materials": []},
                    "goal": {
                        "statement": "g",
                        "check": {"judge_id": "exact_match"},
                        "max_attempts": 3,
                        "accept": "judge",
                    },
                    "scope": [{"resource": "target", "pattern": "*", "actions": ["read"], "risk": "r0"}],
                    "budget": {"usd_milli": usd_milli, "wall_s": 3600, "verify_share": 0.2, "bootstrap_share": 0.3},
                    "env": {"base": "basic", "baseline_ref": "base@1"},
                    "judges": ["exact_match", "replay"],
                },
            },
        ],
    )


@pytest.fixture
def graph(tmp_path):
    return make_graph(tmp_path)


def make_graph(tmp_path, cfg=None):
    reg = TokenRegistry()
    reg.issue({"kind": "human", "id": "cz"}, "tok-human")
    reg.issue({"kind": "sinan", "id": "sn1"}, "tok-sinan")
    reg.issue({"kind": "adapter", "id": "ad1"}, "tok-adapter")
    reg.issue({"kind": "executor", "id": "ex1"}, "tok-exec")
    t = [1000]

    def tick():
        t[0] += 1
        return t[0]

    svc = GraphService(tmp_path / "g.sqlite", cfg or CFG, reg, tick)
    return svc


def lease_bootstrap(svc, pid="p1", reserve=1000):
    out = svc.submit(
        "tok-sinan",
        pid,
        f"lease-{pid}",
        [
            {
                "op": "lease",
                "body": {
                    "kind": "bootstrap",
                    "holder": "sn1",
                    "reserve": {"usd_milli": reserve, "wall_s": 600},
                    "ttl_s": 600,
                },
            }
        ],
    )
    assert out["ok"], out
    return out["results"][0]["id"]


from paoding_adapter.fakeupstream import FakeUpstream  # noqa: E402,F401  （与组装根共用一份）


@pytest.fixture
def upstream():
    u = FakeUpstream()
    yield u
    u.close()


# ---------- 会话测试台：图服务 + Blob + 端点代理 + 工具端点 + 假执行层 + 假 CLI ----------

import hashlib as _hl  # noqa: E402

from paoding_graph.contract import BlobStore  # noqa: E402


class FakeExec:
    """ExecPort 的进程内替身：不起容器，按执行层同一形状登记 exec 类 Artifact（执行层令牌）。"""

    def __init__(self, graph, blobs):
        self.graph, self.blobs, self.calls, self.destroyed = graph, blobs, [], []

    def destroy(self, sid):
        self.destroyed.append(sid)

    def exec(self, sid, cmd, pid, idem_key, timeout_s=60, cwd="/workspace", register_as="exec"):
        from paoding_executor.contract import ExecResult

        self.calls.append(cmd)
        data = f"$ {cmd}\nok\n".encode()
        h = self.blobs.put(data)
        prov = {
            "sandbox_id": sid,
            "base": "basic",
            "baseline_ref": "base@1",
            "tool": "shell",
            "command": cmd,
            "cwd": cwd,
            "exit_code": 0,
            "touched": [],
            "started_at": 1,
            "ended_at": 2,
            "truncated": False,
        }
        out = self.graph.submit(
            "tok-exec",
            pid,
            idem_key,
            [
                {
                    "op": "register_artifact",
                    "body": {
                        "hash": h,
                        "size": len(data),
                        "media_type": "text/plain; charset=utf-8",
                        "class": "exec",
                        "exec": prov,
                    },
                }
            ],
        )
        assert out["ok"], out
        return ExecResult(out["results"][0]["id"], h, 0, data.decode(), False, prov)


class Rig:
    def __init__(self, tmp_path, graph, upstream):
        from paoding_adapter import backend as be
        from paoding_adapter.mcp import ToolEndpoint
        from paoding_adapter.proxy import EndpointProxy, PriceTable, ProxyConfig
        from paoding_adapter.session import AdapterConfig, SessionRunner

        self.tmp, self.graph, self.upstream = tmp_path, graph, upstream
        self.blobs = BlobStore(tmp_path / "blobs")
        self.proxy = EndpointProxy(
            ProxyConfig(upstream.url, "sk-fake-upstream", "tok-adapter"), PriceTable.load(PRICES), graph
        )
        self.proxy.serve()
        self.endpoint = ToolEndpoint()
        self.endpoint.serve()
        self.executor = FakeExec(graph, self.blobs)
        self.cfg = AdapterConfig(
            root=tmp_path / "sessions",
            renew_s=60,
            stall_s=30,
            judges_cfg=CFG.judges,
            binding=be.CliBinding(program=be.fake_program()),
            events=graph.events,  # 事件账的读口（组装根里也接着）：接续的各记各的账要用，别的不读它
        )
        self.runner = SessionRunner(
            self.cfg, graph, graph, self.blobs, graph.tokens, self.proxy, self.endpoint, self.executor
        )
        self.statement = "statement p1"

    def put_input(self, content: bytes, pid="p1"):
        h = self.blobs.put(content)
        out = self.graph.submit(
            "tok-human",
            pid,
            "in-" + _hl.sha256(content).hexdigest()[:8],
            [
                {
                    "op": "register_artifact",
                    "body": {"hash": h, "size": len(content), "media_type": "text/plain", "class": "input"},
                }
            ],
        )
        return out["results"][0]["id"]

    def script(self, steps, resume_steps=(), resumes=None):
        """resumes：第 n 次续接跑第 n 份步骤（用完了一步也不跑），给做完模型的续接用；
        不给就每次续接都跑 resume_steps。"""
        p = self.tmp / f"script-{len(list(self.tmp.glob('script-*')))}.json"
        doc = {"steps": list(steps), "resume_steps": list(resume_steps)}
        if resumes is not None:
            doc["resumes"] = [list(x) for x in resumes]
        p.write_text(json.dumps(doc))
        self.cfg.extra_env = {"PD_FAKE_SCRIPT": str(p)}
        return p

    def run(self, lease_id, pid="p1", **kw):
        return self.runner.run(pid, lease_id, statement=self.statement, sandbox_id="sb-test", **kw)

    def close(self):
        self.proxy.close()
        self.endpoint.close()


@pytest.fixture
def rig(tmp_path, graph, upstream):
    r = Rig(tmp_path, graph, upstream)
    open_problem(graph)
    yield r
    r.close()


# ---------- 真执行层的会话测试台：Docker 沙箱 + 题目环境容器 + 假 CLI（需要本机 Docker） ----------

import shutil  # noqa: E402
import subprocess  # noqa: E402
import uuid  # noqa: E402

IMAGE = "python:3.12-slim"
FETCH = "python -c \"import urllib.request as u;print(u.urlopen('http://{host}:8080/{path}',timeout=5).read().decode().strip())\""
PROBE = (
    'python -c "import socket,sys;s=socket.socket();s.settimeout(3);'
    "sys.exit(0 if s.connect_ex(('{h}',{p}))==0 else 7)\""
)


def docker_ok() -> bool:
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        return False
    return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode == 0


def open_net_problem(svc, pid, targets, usd_milli=5000, expect=None, max_attempts=3):
    """scope 是真的网络地址：targets = [(容器名, risk), …]。env.base 是基础规格名，由 Adapter 配置映射到镜像。"""
    st = b"statement " + pid.encode()
    out = svc.submit(
        "tok-human",
        pid,
        f"open-{pid}",
        [
            {
                "op": "register_artifact",
                "body": {
                    "hash": hashlib.sha256(st).hexdigest(),
                    "size": len(st),
                    "media_type": "text/plain",
                    "class": "input",
                },
            },
            {
                "op": "open_problem",
                "body": {
                    "title": "取回目标上的取值",
                    "origin": {"statement_ref": "$0", "materials": []},
                    "goal": {
                        "statement": "取回 /value 的内容并原样提交",
                        "check": {"judge_id": "exact_match", "expect": expect or {}},
                        "max_attempts": max_attempts,
                        "accept": "judge",
                    },
                    "scope": [
                        {"resource": "net", "pattern": f"{name}:8080", "actions": ["connect"], "risk": risk}
                        for name, risk in targets
                    ],
                    "budget": {"usd_milli": usd_milli, "wall_s": 3600, "verify_share": 0.2, "bootstrap_share": 0.3},
                    "env": {"base": "basic", "baseline_ref": "basic@1"},
                    "judges": ["exact_match", "replay"],
                },
            },
        ],
    )
    assert out["ok"], out
    return out


class DockerRig(Rig):
    """与 Rig 相同的接线，执行层换成真的：会话自己按租约起沙箱、结束时销毁。"""

    def __init__(self, tmp_path, graph, upstream):
        from paoding_executor.contract import DockerExecutor, EnvManager

        super().__init__(tmp_path, graph, upstream)
        self.executor = DockerExecutor(graph, self.blobs, "tok-exec")
        self.runner.executor = self.executor
        self.cfg.bases = {"basic": IMAGE}
        self.envs = EnvManager()
        self.scripts = {}
        self.cfg.env_for = lambda lease: {"PD_FAKE_SCRIPT": str(self.scripts[lease["kind"]])}

    def target(self, files: dict[str, str]) -> str:
        """一个通用的 HTTP 环境容器，按路径给出固定内容。内容经环境变量传入，不落在宿主上。"""
        name = f"pdt-{uuid.uuid4().hex[:8]}"
        boot = "mkdir -p /srv && cd /srv && python -c \"import os,json;[open(k,'w').write(v) for k,v in json.loads(os.environ['FILES']).items()]\" && exec python -m http.server 8080"  # noqa: E501
        self.envs.start(name, IMAGE, env={"FILES": json.dumps(files)}, command=["sh", "-c", boot], ready_port=8080)
        return name

    def script_for(self, role, steps, resume_steps=()):
        p = self.tmp / f"script-{role}-{len(list(self.tmp.glob('script-*')))}.json"
        p.write_text(json.dumps({"steps": list(steps), "resume_steps": list(resume_steps)}))
        self.scripts[role] = p
        return p

    def run(self, lease_id, pid="p1", **kw):
        return self.runner.run(pid, lease_id, statement=self.statement, **kw)

    def sandboxes(self):
        out = (
            subprocess.run(
                [
                    "docker",
                    "ps",
                    "-a",
                    "--filter",
                    "label=paoding.role=sandbox",
                    "--filter",
                    f"label=paoding.owner={self.executor.owner}",
                    "--format",
                    "{{.Names}}",
                ],
                capture_output=True,
            )
            .stdout.decode()
            .split()
        )
        return sorted(out)

    def close(self):
        super().close()
        self.executor.close()
        self.envs.close()


@pytest.fixture
def drig(tmp_path, graph, upstream):
    r = DockerRig(tmp_path, graph, upstream)
    yield r
    r.close()
