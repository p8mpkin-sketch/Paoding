"""原形臂“能力完整”一档的转发层（执行模型重做 17 §15.3）。只用标准库，以 `python3 -I` 在容器里跑。

参照程序所在的网络是内部网络并且隔离网关：没有出站路由，也到不了宿主。它连得到的只有同一张网络上的这个转发层，
而转发层只听写明的那些端口，每个端口只通向写明的一个上游。没写的端口没有人听，连上来就是“拒绝连接”：
公网、那台电脑上别的服务、焚决自己的口，都因此够不到。转发层不看内容，不持有任何密钥或令牌。

    yuanxing_forward.py <规则> [<规则> …]

规则两种：

    <端口>=<上游>            上游是 Unix 套接字路径，或 tcp:<主机>:<端口>（模型端点代理、题面写明的平台服务）
    <低>-<高>=tcp:<主机>     一段端口，各自转到那台主机的同一个端口（平台发给实例的那一段口；平台每起一次实例换一个）

一段端口可以有几千个，所以所有监听口由一个线程经 selectors 一起等，不是每个口一个线程；每条连接两个转发线程。
全部听上之后在标准输出写一行 `ready <监听口的个数>`。上游连不上时，立刻关掉这条连接：从里面看是“连上了，马上被关”，
探针据此分得清“转发层在听”与“上游真的通”（`yuanxing_probe.py` 的 allow 一类）。
"""

import resource
import selectors
import socket
import sys
import threading
from collections.abc import Callable

Connect = Callable[[], socket.socket]
MAX_PORTS = 20000  # 一条规则至多这么多口：再多就不像“一段”，多半是写错了
SPARE_FILES = 1024  # 监听口之外留给连接的文件数（一条连接两个）


def pump(a: socket.socket, b: socket.socket) -> None:
    try:
        while chunk := a.recv(65536):
            b.sendall(chunk)
    except OSError:
        pass
    finally:
        for s, how in ((b, socket.SHUT_WR), (a, socket.SHUT_RD)):
            try:
                s.shutdown(how)
            except OSError:
                pass


def bridge(client: socket.socket, connect: Connect) -> None:
    try:
        up = connect()
    except OSError:
        client.close()
        return
    t = threading.Thread(target=pump, args=(client, up), daemon=True)
    t.start()
    pump(up, client)
    t.join()
    client.close()
    up.close()


def to_unix(path: str) -> Connect:
    def connect() -> socket.socket:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(path)
        return s

    return connect


def to_tcp(host: str, port: int) -> Connect:
    def connect() -> socket.socket:
        s = socket.create_connection((host, port), timeout=10)
        s.settimeout(None)  # 超时只管建连：流式响应可以很久没有字节
        return s

    return connect


def parse(rule: str) -> list[tuple[int, str]]:
    """一条规则 → [(监听口, 上游)]。写得不对就抛 ValueError，转发层不起：宁可不起，也不听一个没写明的口。"""
    ports, sep, target = rule.partition("=")
    if not sep or not target:
        raise ValueError(f"规则要写成 <端口>=<上游> 或 <低>-<高>=tcp:<主机>：{rule!r}")
    if "-" in ports:
        lo, hi = (int(x) for x in ports.split("-", 1))
        if not (target.startswith("tcp:") and ":" not in target[4:] and target[4:]):
            raise ValueError(f"一段端口的上游只写主机（tcp:<主机>），各口转到同一个端口：{rule!r}")
        if not 1 <= lo <= hi <= 65535 or hi - lo + 1 > MAX_PORTS:
            raise ValueError(f"端口段不对或太长（至多 {MAX_PORTS} 个）：{rule!r}")
        return [(p, f"{target}:{p}") for p in range(lo, hi + 1)]
    port = int(ports)
    if not 1 <= port <= 65535:
        raise ValueError(f"端口不对：{rule!r}")
    if target.startswith("tcp:"):
        host, _, up = target[4:].rpartition(":")
        if not host or not 1 <= int(up) <= 65535:
            raise ValueError(f"上游要写成 tcp:<主机>:<端口>：{rule!r}")
    return [(port, target)]


def upstream(target: str) -> Connect:
    if target.startswith("tcp:"):
        host, _, port = target[4:].rpartition(":")
        return to_tcp(host, int(port))
    return to_unix(target)


def plan(rules: list[str]) -> dict[int, str]:
    table: dict[int, str] = {}
    for rule in rules:
        for port, target in parse(rule):
            if port in table:
                raise ValueError(f"端口 {port} 写了两次")
            table[port] = target
    if not table:
        raise ValueError("一条规则都没有")
    return table


def room_for(need: int) -> int:
    """把这个进程能开的文件数抬到 need（不超过硬上限）。够了返回 0，不够返回实际的上限。"""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != resource.RLIM_INFINITY and soft < need:
        want = need if hard == resource.RLIM_INFINITY else min(need, hard)
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
        except (ValueError, OSError):
            pass
        soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    return 0 if soft == resource.RLIM_INFINITY or soft >= need else int(soft)


def main(argv: list[str]) -> int:
    try:
        table = plan(argv)
    except ValueError as e:
        sys.stderr.write(f"{e}\n")
        return 2
    short = room_for(len(table) + SPARE_FILES)
    if short:
        sys.stderr.write(
            f"要听 {len(table)} 个口，这个容器能开的文件数只有 {short}：把容器的文件数上限调高，或把口段收窄\n"
        )
        return 3
    sel = selectors.DefaultSelector()
    for port, target in sorted(table.items()):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", port))
        srv.listen(64)
        srv.setblocking(False)
        sel.register(srv, selectors.EVENT_READ, upstream(target))
    sys.stdout.write(f"ready {len(table)}\n")
    sys.stdout.flush()
    while True:
        for key, _ in sel.select():
            heard = key.fileobj
            assert isinstance(heard, socket.socket)
            try:
                client, _ = heard.accept()
            except OSError:
                continue
            client.setblocking(True)
            threading.Thread(target=bridge, args=(client, key.data), daemon=True).start()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
