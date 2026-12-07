"""数据目录的写者锁（live.py）：全栈在跑时 pd 把写交给它，不在它背后写；没有全栈时照旧本机写。

全栈在这里用一个图服务加 HTTP 演：拿住写者锁、留下地址，与组装根（scripts/stack.py 的 start）做的一样。
在真栈上、在途会话收到提示与追问开出新一轮的那一条在 tests/integration/test_stack_pd_writes.py。
"""

import io
import json
import socket

import pytest
from test_pd import (
    PROBLEM,  # noqa: F401
    home,  # noqa: F401  fixture
)

from paoding_graph.contract import BlobStore, Config, GraphHttp, GraphService, TokenRegistry
from paoding_pd import live
from paoding_pd.cli import Local, default_judges, main


def pd(home, *args):
    buf = io.StringIO()
    code = main(["--home", str(home / "data"), "--actor", "cz", *args], out=buf, read=lambda _: "yes")
    return code, buf.getvalue()


class Running:
    """演一套运行中的全栈：同一个数据目录上的图服务与 HTTP，人的令牌写在 human.token，拿着写者锁。"""

    def __init__(self, data):
        data.mkdir(parents=True, exist_ok=True)
        (data / "human.token").write_text("tok-stack")
        reg = TokenRegistry()
        reg.issue({"kind": "human", "id": "human"}, "tok-stack")
        self.svc = GraphService(data / "g.sqlite", Config(judges=default_judges()), reg)
        self.app = GraphHttp(self.svc, BlobStore(data / "blobs"))
        self.lock = live.WriterLock(data, wait_s=1)
        self.url = self.app.serve()
        self.lock.announce(self.url)

    def close(self):
        self.app.close()
        self.lock.release()


@pytest.fixture
def stack(home):  # noqa: F811
    s = Running(home / "data")
    yield s
    s.close()


AS_IT = "：事件上的身份是它的那一个人（human）"
NOT_ME = AS_IT + "，不是 --actor 给的 cz"


def via(stack, who=""):
    return f"[证据] 这次写交给了运行中的全栈（{stack.url}）{who}\n"


def test_with_a_running_stack_every_write_goes_through_it_and_it_sees_them_at_once(home, stack):  # noqa: F811
    code, out = pd(home, "problem", "open", str(home / "p.yaml"))
    assert code == 0 and out.startswith("[证据] 已开题 p1\n") and "reversibility = r0" in out  # 画像读自写完补读的状态
    # 输出末尾说清楚：写交给了全栈，事件上的身份是它的那一个人，不是 --actor 给的
    assert out.endswith(via(stack, NOT_ME))
    assert "p1" in stack.svc.state["problems"]  # 运行中的图服务当场就有，不用重启
    code, out = pd(home, "--pid", "p1", "hint", "add", "先看配置文件")
    assert code == 0 and out == "[证据] 已加 h_4\n" + via(stack, NOT_ME)
    code, out = pd(home, "--actor", "human", "--pid", "p1", "hint", "add", "再看日志")
    assert code == 0 and out == "[证据] 已加 h_5\n" + via(stack, AS_IT)
    assert stack.svc.state["hints"]["h_4"]["text"] == "先看配置文件"
    assert pd(home, "profile", "p1", "--override", "info=partial", "--reason", "材料不全")[0] == 0
    assert stack.svc.state["problems"]["p1"]["profile"]["info"] == "partial"
    assert pd(home, "--pid", "p1", "hint", "close", "h_4")[0] == 0
    assert stack.svc.state["hints"]["h_4"].get("closed")
    code, out = pd(home, "status", "p1")  # 只读：不写，不说
    assert code == 0 and "交给了运行中的全栈" not in out
    # 写都经它：事件的身份是它的令牌的那个人，链头与日志一致
    evs = stack.svc.events("p1")
    assert {e["actor"]["id"] for e in evs if e["actor"]["kind"] == "human"} == {"human"}
    assert stack.svc.head() == evs[-1]["seq"]


def test_a_rejection_from_the_stack_reads_the_same_as_a_local_one(home, stack):  # noqa: F811
    assert pd(home, "problem", "open", str(home / "p.yaml"))[0] == 0
    code, out = pd(home, "--pid", "p1", "hint", "close", "h_99")
    assert code == 1 and out.startswith("[证据] 被拒：") and "h_99" not in stack.svc.state["hints"]
    assert out.endswith(via(stack))  # 被拒没有事件，就不说身份


def test_without_a_running_stack_pd_writes_locally_and_first_reads_what_others_wrote(home):  # noqa: F811
    code, out = pd(home, "problem", "open", str(home / "p.yaml"))
    assert code == 0 and "交给了运行中的全栈" not in out  # 本机写，身份就是 --actor，不多说
    stale = Local(home / "data", {"kind": "human", "id": "cz"})  # 先打开、先回放
    assert pd(home, "--pid", "p1", "hint", "add", "甲")[0] == 0  # 别的 pd 在它之后写了一条
    out = stale.submit("p1", "k-close", [{"op": "hint", "body": {"close": "h_4"}}])
    assert out["ok"], out  # 在锁里先补读：认得别人刚加的 h_4
    assert stale.graph.state["hints"]["h_4"].get("closed")
    assert not (home / "data" / live.ADDR).exists()


def test_the_lock_held_with_no_live_stack_behind_it_writes_nothing(home, monkeypatch):  # noqa: F811
    assert pd(home, "problem", "open", str(home / "p.yaml"))[0] == 0
    data = home / "data"
    n = len(Local(data, {"kind": "human", "id": "cz"}).graph.events("p1"))
    monkeypatch.setattr(live, "WAIT_S", 0.3)
    held = live.WriterLock(data, wait_s=0)
    try:
        # 地址文件是崩溃的全栈留下的：进程已经不在了
        (data / live.ADDR).write_text(json.dumps({"url": "http://127.0.0.1:9", "pid": 2**22 + 12345}))
        assert live.address(data) is None
        with pytest.raises(SystemExit, match="找不到运行中的全栈"):
            pd(home, "--pid", "p1", "hint", "add", "乙")
        # 地址是活的进程留下的：先是读不到人的令牌，再是口没人听、连不上，都不写
        held.announce("http://127.0.0.1:9")
        with pytest.raises(SystemExit, match="读不到人的令牌"):
            pd(home, "--pid", "p1", "hint", "add", "乙")
        (data / "human.token").write_text("tok")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        held.announce(f"http://127.0.0.1:{port}")
        with pytest.raises(SystemExit, match="连不上"):
            pd(home, "--pid", "p1", "hint", "add", "乙")
    finally:
        held.release()
    assert len(Local(data, {"kind": "human", "id": "cz"}).graph.events("p1")) == n
    assert pd(home, "--pid", "p1", "hint", "add", "乙")[0] == 0  # 锁放了：本机写


def test_a_second_writer_on_the_same_data_dir_is_turned_away(tmp_path):
    first = live.WriterLock(tmp_path, wait_s=0)
    first.announce("http://127.0.0.1:8100")
    try:
        with pytest.raises(live.WriterBusy, match="127.0.0.1:8100"):
            live.WriterLock(tmp_path, wait_s=0.2)
        with live.claim(tmp_path) as mine:
            assert not mine
    finally:
        first.release()
    assert not (tmp_path / live.ADDR).exists()
    with live.claim(tmp_path) as mine:
        assert mine
    live.WriterLock(tmp_path, wait_s=0).release()  # 放了之后谁都拿得到
