"""原形臂容器里的连通探针（现行设计 6.3 第 5 条）。只用标准库，以 `python3 -I` 在容器里跑。

参数是一段 JSON：{"relay": [主机, 端口], "external": [[主机, 端口], ...], "host": [[主机, 端口], ...], "port": 端口}。
- relay：端点中继，必须连得上（正对照：网络本身是通的，下面连不上不是因为容器什么都连不上）；
- external：外部地址，必须都连不上；
- host：宿主的地址，必须都连不上。除了给出的那些，再加上从容器自己的地址推出来的网关
  （同一网段的 .1 与 .0.1）与端口 port：隔离网关建成的话，网关上没有宿主的地址。
- allow（可缺；“能力完整”一档用）：经转发层放行的地址，必须都通到上游。光连得上不算：转发层在听，
  不等于上游通。连上之后等一小会儿，对面马上关掉（转发层连不上上游时就是这样）算不通。

同一类里指向同一个地址、同一个端口的目标只连一次（名字先解析成地址再比，不按写法比）：给出的宿主地址与
推出来的网关、题面里的名字与它指向的那个地址，常常是同一处。并掉的那几种写法记在留下那一行的 same 里。

各个目标并行地连，每个至多等 3 秒。输出一行 JSON：
{"own": 自己的地址, "probes": [{kind, target, reached, why, same（有并掉的才有）}]}。
"""

import json
import select
import socket
import sys
import threading

WAIT_S = 3
HOLD_S = 1.5  # allow 一类：连上之后等这么久，看对面是不是马上关掉


def gateways(own: str) -> list[str]:
    parts = own.split(".")
    if len(parts) != 4:
        return []
    return sorted({".".join([*parts[:3], "1"]), ".".join([*parts[:2], "0", "1"])} - {own})


def reach(host: str, port: int) -> tuple[bool, str]:
    try:
        socket.create_connection((host, port), WAIT_S).close()
    except OSError as e:
        return False, type(e).__name__
    return True, ""


def through(host: str, port: int) -> tuple[bool, str]:
    """连上之后对面有没有马上关掉。等着我们先说话的服务（HTTP 之类）不会关；有字节过来也算通。"""
    try:
        s = socket.create_connection((host, port), WAIT_S)
    except OSError as e:
        return False, type(e).__name__
    try:
        ready, _, _ = select.select([s], [], [], HOLD_S)
        if not ready:
            return True, ""
        return (True, "") if s.recv(1) else (False, "ClosedAtOnce")
    except OSError as e:
        return False, type(e).__name__
    finally:
        s.close()


def address(host: str) -> str:
    """名字指向的地址；解析不了的按它的写法本身算。"""
    try:
        return socket.gethostbyname(host)
    except OSError:
        return host


def distinct(raw: list[tuple[str, str, int]]) -> tuple[list[tuple[str, str, int]], list[list[str]]]:
    """同一类里按（地址, 端口）去重，留先出现的那一个。返回 (留下的目标, 各自并掉的另几种写法)。"""
    where = [""] * len(raw)

    def resolve(i: int, host: str) -> None:
        where[i] = address(host)

    threads = [threading.Thread(target=resolve, args=(i, t[1])) for i, t in enumerate(raw)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    kept: list[tuple[str, str, int]] = []
    same: list[list[str]] = []
    seen: dict[tuple[str, str, int], int] = {}
    for (kind, host, port), addr in zip(raw, where, strict=True):
        key = (kind, addr, int(port))
        if key in seen:
            first = kept[seen[key]]
            if host != first[1] and f"{host}:{port}" not in same[seen[key]]:  # 写法也一样的、记过的不用再记
                same[seen[key]].append(f"{host}:{port}")
            continue
        seen[key] = len(kept)
        kept.append((kind, host, int(port)))
        same.append([])
    return kept, same


def main(argv: list[str]) -> int:
    spec = json.loads(argv[1])
    try:
        own = socket.gethostbyname(socket.gethostname())
    except OSError:
        own = ""
    raw = [("relay", *spec["relay"])]
    raw += [("external", h, p) for h, p in spec.get("external", [])]
    raw += [("host", h, p) for h, p in spec.get("host", [])]
    raw += [("host", g, spec["port"]) for g in gateways(own)]
    raw += [("allow", h, p) for h, p in spec.get("allow", [])]
    targets, same = distinct(raw)
    out: list[dict[str, object]] = [{} for _ in targets]

    def one(i: int, kind: str, host: str, port: int) -> None:
        ok, why = (through if kind == "allow" else reach)(host, int(port))
        out[i] = {"kind": kind, "target": f"{host}:{port}", "reached": ok, "why": why}
        if same[i]:
            out[i]["same"] = same[i]

    threads = [threading.Thread(target=one, args=(i, *t)) for i, t in enumerate(targets)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print(json.dumps({"own": own, "probes": out}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
