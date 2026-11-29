"""原形臂容器里的连通探针（现行设计 6.3 第 5 条）。只用标准库，以 `python3 -I` 在容器里跑。

参数是一段 JSON：{"relay": [主机, 端口], "external": [[主机, 端口], ...], "host": [[主机, 端口], ...], "port": 端口}。
- relay：端点中继，必须连得上（正对照：网络本身是通的，下面连不上不是因为容器什么都连不上）；
- external：外部地址，必须都连不上；
- host：宿主的地址，必须都连不上。除了给出的那些，再加上从容器自己的地址推出来的网关
  （同一网段的 .1 与 .0.1）与端口 port：隔离网关建成的话，网关上没有宿主的地址。

各个目标并行地连，每个至多等 3 秒。输出一行 JSON：{"own": 自己的地址, "probes": [{kind, target, reached, why}]}。
"""

import json
import socket
import sys
import threading

WAIT_S = 3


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


def main(argv: list[str]) -> int:
    spec = json.loads(argv[1])
    try:
        own = socket.gethostbyname(socket.gethostname())
    except OSError:
        own = ""
    targets = [("relay", *spec["relay"])]
    targets += [("external", h, p) for h, p in spec.get("external", [])]
    targets += [("host", h, p) for h, p in spec.get("host", [])]
    targets += [("host", g, spec["port"]) for g in gateways(own)]
    out: list[dict[str, object]] = [{} for _ in targets]

    def one(i: int, kind: str, host: str, port: int) -> None:
        ok, why = reach(host, int(port))
        out[i] = {"kind": kind, "target": f"{host}:{port}", "reached": ok, "why": why}

    threads = [threading.Thread(target=one, args=(i, *t)) for i, t in enumerate(targets)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print(json.dumps({"own": own, "probes": out}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
