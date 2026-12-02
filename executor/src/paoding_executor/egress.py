"""出口网关（执行模型重做 17 §7.2；体质变更 006-10）。每个任务级环境一个，跑在自己的容器里。

执行环境不带自己的网络：它加入网关容器的网络命名空间，全部出站都经过网关在这个命名空间里装的规则。
规则只有网关改得动（要管网络的能力，执行环境没有）。网关做三件事：

1. **按地址放行。** 出站缺省全拒。放行的是「地址 . 端口」的集合：写明地址的规则直接进集合；写名字的规则，
   名字被解析出来的地址才进集合。只放 TCP。到宿主、到私网、到容器引擎自带解析器的连接，不在集合里就是拒。
   规则可以盖一段端口（`低-高`；整台主机就是 1-65535，体质变更 006-8）：每一种区间一个地址集合加两条规则，
   换表时连同规则一起重排。解析出的地址，不论进的是哪一种集合，都放行 6 小时、有流量就续上。
2. **名字解析。** 执行环境的解析配置指向这里（127.0.0.1:53）。只回答放行的名字：先把解析出的地址放行，
   再回答，所以第一次连接就通。没放行的名字答“拒绝”，并记一笔。只答 IPv4 地址；问 IPv6 地址的答“没有”。
3. **记账。** 新建的放行连接、被拒的连接、被拒的名字，各记到最近一次的时刻，供执行层按命令的起止时刻取
   （访问摘要 touched，与“被出口拦下”的原因码）。
4. **有几样放行表也开不了**（硬拒，排在放行之前）：链路本地地址（云上的元数据服务在这一段）、不经回环口的
   回环地址、这个命名空间的各个网关地址与容器服务给宿主起的名字解析出的地址（都是宿主本身）；以及到私网
   地址的保留端口（焚决自己的服务口，由执行层给）。本机题目容器不受保留端口这一条管：它们是点名的目标。
   授权范围里写名字的规则，名字解析到私网地址时不放行（名字是别人的，指到哪里由别人定）；要访问私网里的
   服务，规则里直接写地址。包源表里的名字不受这一条管（表是部署的人维护的，可以指向内网镜像）。

网关自己向上游解析时用带标记的套接字，规则放行带标记的包。给套接字打标记要管网络的能力：执行环境与它同在
一个网络命名空间，但没有这项能力，借不了这条路（核对过，17 §16 第 2 条）。

本文件只用标准库与 nft 命令，源码经 `python3 -c` 传进网关容器：

    python3 -u -c <源码> serve '{"sock": "/run/pdgw.sock"}'

控制口是容器文件系统里的一个套接字（不在网络命名空间里，执行环境够不到），执行层经 `docker exec` 用它：
一行 JSON 请求，一行 JSON 应答。`set` 换整张放行表，`seen` 取某一时刻之后的记账，`ping` 看它活着没有。
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from typing import Any

MARK = 0x70616F  # 网关自己的连接带的标记
DOCKER_DNS = "127.0.0.11"  # 容器引擎自带的解析器：只有它认得本机题目容器的名字
KEEP_S = 6 * 3600  # 解析出的地址放行这么久；有流量就续上。启动参数 keep_s 可另给（测试用短的）
SEEN_S = 3600  # 记账留这么久
SLACK_MS = 20  # 取“某一刻之后碰过的”时多留这么多
EVENTS = 4000  # 被拒的名字留这么多条
LOOKUPS = 64  # 同时在办的解析至多这么多条
VERSION = 2  # 控制口的版本：执行层与在跑的网关对不上时，网关要换
IPS_KEPT = 20000  # “这个地址是替哪个名字放行的”记到这么多条就清一次过期的
TYPE_A, TYPE_AAAA = 1, 28

PRIVATE = "10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10"
HARD = "0.0.0.0/8, 127.0.0.0/8, 169.254.0.0/16, 224.0.0.0/3"  # 另加宿主的地址，启动与换表时现查
HOST_NAMES = ("host.docker.internal", "gateway.docker.internal")  # 容器服务给宿主起的名字（有的平台才有）


def rules(keep_s: int = KEEP_S) -> str:
    """网关启动时装的整张表。keep_s：解析出的地址放行多久（秒）。"""
    return f"""
table inet egress
delete table inet egress
table inet egress {{
  set hard4 {{ type ipv4_addr; flags interval; auto-merge; elements = {{ {HARD} }} }}
  set private4 {{ type ipv4_addr; flags interval; elements = {{ {PRIVATE} }} }}
  set reserved {{ type inet_service; }}
  set local4 {{ type ipv4_addr . inet_service; flags dynamic,timeout; timeout {keep_s}s; size 65535; }}
  set static4 {{ type ipv4_addr . inet_service; }}
  set allowed4 {{ type ipv4_addr . inet_service; flags dynamic,timeout; timeout {keep_s}s; size 65535; }}
  set seen4 {{ type ipv4_addr . inet_service; flags dynamic,timeout; timeout {SEEN_S}s; size 65535; }}
  set denied4 {{ type ipv4_addr . inet_service; flags dynamic,timeout; timeout {SEEN_S}s; size 65535; }}
  set deniedu4 {{ type ipv4_addr . inet_service; flags dynamic,timeout; timeout {SEEN_S}s; size 8192; }}
  chain out {{
    type filter hook output priority 0; policy drop;
    meta mark {MARK} accept
    ip daddr {DOCKER_DNS} reject
    oifname "lo" accept
    ip daddr @hard4 jump deny
    ct state established,related ip daddr . tcp dport @local4 update @local4 {{ ip daddr . tcp dport }} accept
    ct state new ip daddr . tcp dport @local4 jump pass
    meta l4proto tcp jump span_local
    ip daddr @private4 tcp dport @reserved jump deny
    ct state established,related ip daddr . tcp dport @static4 accept
    ct state established,related ip daddr . tcp dport @allowed4 update @allowed4 {{ ip daddr . tcp dport }} accept
    ct state new ip daddr . tcp dport @static4 jump pass
    ct state new ip daddr . tcp dport @allowed4 jump pass
    meta l4proto tcp jump span
    jump deny
  }}
  chain span_local {{
  }}
  chain span {{
  }}
  chain pass {{
    update @seen4 {{ ip daddr . tcp dport }}
    accept
  }}
  chain deny {{
    meta l4proto tcp update @denied4 {{ ip daddr . tcp dport }}
    meta l4proto udp update @deniedu4 {{ ip daddr . udp dport }}
    meta l4proto tcp reject with tcp reset
    reject
  }}
  chain in {{
    type filter hook input priority 0; policy drop;
    iifname "lo" accept
    ct state established,related accept
  }}
}}
"""


# 记账与放行、拒绝各是各的规则：记账的集合满了（把一台放行了整机的主机从头扫到尾就会），那一条记不上，
# 连接照样按前面的判定放行或拒掉。写在同一条规则里的话，记不上会让整条规则不算数。
#
# 盖一段端口的规则（低 < 高）不进「地址 . 端口」的集合：每一种区间一个只装地址的集合（s_/l_/a_ 加低与高），
# 配一条“目的地在这个集合里、端口在这一段里”的规则，放在 span_local（本机题目容器，排在保留端口那一条之前）
# 或 span（其余）。这两条链与这些集合在换表时整个重排。名字解析出来的地址（l_、a_）与「地址 . 端口」的集合
# 一样带寿命：放行 keep_s 秒，有流量就续（已建的连接上的包经过时把集合里的这个地址续满）；名字换了地址，
# 旧地址没人用了，到期自己失效。写明地址的（s_）是人写的，不设寿命，留到规则被撤。

_LOCK = threading.Lock()
_names: dict[str, list[tuple[int, int]]] = {}  # 放行的名字 → 端口区间（单个端口是 低 = 高）
_local: set[str] = set()  # 其中是本机题目容器的（问容器引擎自带的解析器）
_private_ok: set[str] = set()  # 其中可以解析到私网地址的（包源表里的名字）
_static: set[tuple[str, int, int]] = set()  # 写明地址的规则：地址、低、高
_ips: dict[str, dict[str, int]] = {}  # 地址 → {名字: 最近一次解析出它的时刻}
_latest: dict[str, frozenset[str]] = {}  # 名字 → 最近一次解析给的地址（它现在的地址）
_denied_names: deque[tuple[int, str]] = deque(maxlen=EVENTS)
_resolvers: list[str] = []
_span_sets: set[str] = set()  # 现在装着的区间集合的名字
_keep = [KEEP_S]  # 解析出的地址放行多久（秒）：启动时定


def now_ms() -> int:
    return int(time.time() * 1000)


def log(**kw: Any) -> None:
    kw["t"] = now_ms()
    sys.stdout.write(json.dumps(kw, sort_keys=True, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def nft(script: str) -> bool:
    """一段脚本是一次原子提交：要么全装上，要么一条也不装。"""
    p = subprocess.run(["nft", "-f", "-"], input=script.encode(), capture_output=True)
    if p.returncode:
        log(event="nft_error", err=p.stderr.decode("utf-8", "replace")[-300:])
    return p.returncode == 0


def ext_resolvers(path: str = "/etc/resolv.conf") -> list[str]:
    """容器引擎记在解析配置注释里的外部解析器（`# ExtServers: [a b]`）。写成 host(…) 的是宿主回环上的，
    从这里够不到，只能经容器引擎自带的解析器转。"""
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return []
    m = re.search(r"ExtServers:\s*\[([^\]]*)\]", text)
    return [x for x in (m.group(1).split() if m else []) if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", x)]


# ---------- 名字解析 ----------


def question(msg: bytes) -> tuple[str, int, int]:
    """(名字, 类型, 问题段结束的位置)。只认一个问题、不压缩的名字；不成形的抛 ValueError。"""
    if len(msg) < 17 or struct.unpack("!H", msg[4:6])[0] != 1:
        raise ValueError("不是只带一个问题的询问")
    i, labels = 12, []
    while msg[i]:
        n = msg[i]
        if n & 0xC0 or i + 1 + n >= len(msg):
            raise ValueError("名字不成形")
        labels.append(msg[i + 1 : i + 1 + n].decode("ascii", "replace"))
        i += 1 + n
    if i + 5 > len(msg):
        raise ValueError("问题段不完整")
    return ".".join(labels).lower(), struct.unpack("!H", msg[i + 1 : i + 3])[0], i + 5


def _skip_name(msg: bytes, i: int) -> int:
    while True:
        n = msg[i]
        if n == 0:
            return i + 1
        if n & 0xC0:
            return i + 2
        i += 1 + n


def a_records(msg: bytes, i: int) -> list[str]:
    """应答段里的 IPv4 地址（别名链的终点也在这一段里）。"""
    out = []
    for _ in range(struct.unpack("!H", msg[6:8])[0]):
        i = _skip_name(msg, i)
        typ, _cls, _ttl, rdlen = struct.unpack("!HHIH", msg[i : i + 10])
        i += 10
        if typ == TYPE_A and rdlen == 4:
            out.append(socket.inet_ntoa(msg[i : i + 4]))
        i += rdlen
    return out


def reply(msg: bytes, qend: int, rcode: int) -> bytes:
    """只带原问题、没有任何记录的应答。rcode 5 是拒绝，0 是“有这个名字，没有这种记录”。"""
    return msg[:2] + bytes([0x81, 0x80 | rcode]) + b"\0\1\0\0\0\0\0\0" + msg[12:qend]


def ask(msg: bytes, server: str) -> bytes | None:
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        u.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, MARK)
        u.settimeout(4)
        u.sendto(msg, (server, 53))
        while True:
            ans, peer = u.recvfrom(4096)
            if peer[0] == server and ans[:2] == msg[:2]:
                return ans
    except OSError:
        return None
    finally:
        u.close()


_PRIVATE = [(ipaddress.ip_network(n)) for n in (x.strip() for x in PRIVATE.split(","))]


def private(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    return any(a in n for n in _PRIVATE)


def host_addrs() -> set[str]:
    """宿主在这个命名空间里的样子：路由表里的各个网关地址，加容器服务给宿主起的名字解析出的地址。"""
    out: set[str] = set()
    try:
        for line in open("/proc/net/route", encoding="ascii").read().splitlines()[1:]:
            gw = line.split()[2]
            if gw != "00000000":
                out.add(socket.inet_ntoa(bytes.fromhex(gw)[::-1]))
    except (OSError, IndexError, ValueError):
        pass
    for n, name in enumerate(HOST_NAMES):
        labels = b"".join(bytes([len(x)]) + x.encode() for x in name.split("."))
        q = struct.pack("!HHHHHH", 0x7000 + n, 0x0100, 1, 0, 0, 0) + labels + b"\0" + struct.pack("!HH", TYPE_A, 1)
        ans = ask(q, DOCKER_DNS)
        try:
            out.update(a_records(ans, len(q)) if ans else [])
        except (IndexError, struct.error):
            pass
    return out


def spans(ports: Any) -> list[tuple[int, int]]:
    """端口的写法：一个数，或 [低, 高]。归成 (低, 高)，去重排序。不成形的抛 ValueError。"""
    out = set()
    for p in ports:
        pair = (p, p) if type(p) is int else tuple(p) if isinstance(p, list | tuple) and len(p) == 2 else None
        if pair is None or type(pair[0]) is not int or type(pair[1]) is not int or not 0 < pair[0] <= pair[1] < 65536:
            raise ValueError(f"端口不成形：{p!r}")
        out.add(pair)
    return sorted(out)


def elements(triples: set[tuple[str, int, int]]) -> str:
    """「地址 . 端口」集合的元素：只取单个端口的（低 = 高）。"""
    return ", ".join(f"{ip} . {lo}" for ip, lo, hi in sorted(triples) if lo == hi)


def span_set(kind: str, lo: int, hi: int) -> str:
    """盖 低-高 这一段的地址集合的名字。kind：s 写明地址的，l 本机题目容器的，a 名字解析出来的。"""
    return f"{kind}_{lo}_{hi}"


def add_elements(kind: str, exact: str, triples: set[tuple[str, int, int]]) -> str:
    """放行这些「地址、低、高」的脚本：单个端口的进 exact 那个集合，区间的进各自的区间集合（集合要已经在）。"""
    out = f"add element inet egress {exact} {{ {elements(triples)} }}\n" if elements(triples) else ""
    by: dict[tuple[int, int], set[str]] = {}
    for ip, lo, hi in triples:
        if lo < hi:
            by.setdefault((lo, hi), set()).add(ip)
    for (lo, hi), ips in sorted(by.items()):
        out += f"add element inet egress {span_set(kind, lo, hi)} {{ {', '.join(sorted(ips))} }}\n"
    return out


def span_rules(names: dict[str, list[tuple[int, int]]], local: set[str], static: set[tuple[str, int, int]]) -> str:
    """区间那一部分的重排：清掉两条链，删掉旧集合，按这张表建新集合与规则。与换表是同一次提交。"""
    want: dict[str, tuple[str, int, int]] = {}
    for n, ranges in names.items():
        for lo, hi in ranges:
            if lo < hi:
                want[span_set("l" if n in local else "a", lo, hi)] = ("span_local" if n in local else "span", lo, hi)
    for _ip, lo, hi in static:
        if lo < hi:
            want[span_set("s", lo, hi)] = ("span", lo, hi)
    out = "flush chain inet egress span_local\nflush chain inet egress span\n"
    out += "".join(f"delete set inet egress {name}\n" for name in sorted(_span_sets))
    for name, (chain, lo, hi) in sorted(want.items()):
        match = f"ip daddr @{name} tcp dport {lo}-{hi}"
        if name.startswith("s_"):  # 人写明的地址：不设寿命
            out += f"add set inet egress {name} {{ type ipv4_addr; size 65535; }}\n"
            out += f"add rule inet egress {chain} ct state established,related {match} accept\n"
        else:  # 解析出来的：放行 keep_s 秒，已建的连接上有包经过就续满
            out += (
                f"add set inet egress {name} {{ type ipv4_addr; flags dynamic,timeout; timeout {_keep[0]}s; "
                "size 65535; }\n"
            )
            renew = f"update @{name} {{ ip daddr }}"
            out += f"add rule inet egress {chain} ct state established,related {match} {renew} accept\n"
        out += f"add rule inet egress {chain} ct state new {match} jump pass\n"
    _span_sets.clear()
    _span_sets.update(want)
    return out


def resolve(msg: bytes) -> bytes | None:
    try:
        name, qtype, qend = question(msg)
    except (ValueError, IndexError, struct.error):
        return None  # 不成形的询问：不答
    with _LOCK:
        ports = _names.get(name)
        local = name in _local
    if ports is None:
        with _LOCK:
            _denied_names.append((now_ms(), name))
        log(event="dns_deny", name=name)
        return reply(msg, qend, 5)
    if qtype == TYPE_AAAA:
        return reply(msg, qend, 0)
    servers = [DOCKER_DNS] if local or not _resolvers else [*_resolvers, DOCKER_DNS]
    ans = next((a for a in (ask(msg, s) for s in servers) if a is not None), None)
    if ans is None:
        log(event="dns_error", name=name)
        return reply(msg, qend, 2)
    try:
        ips = a_records(ans, qend) if qtype == TYPE_A else []
    except (IndexError, struct.error):
        return reply(msg, qend, 2)
    if ips:
        t = now_ms()
        with _LOCK:
            if name not in _names:  # 解析的这一会儿被撤了
                return reply(msg, qend, 5)
            if not local and name not in _private_ok and any(private(ip) for ip in ips):
                # 别人的名字指到了私网里：不放行，也不把地址告诉执行环境
                _denied_names.append((t, f"{name}（解析到私网地址）"))
                log(event="dns_private", name=name, ips=ips)
                return reply(msg, qend, 5)
            for ip in ips:
                _ips.setdefault(ip, {})[name] = t
            _latest[name] = frozenset(ips)  # 按地址记，不按时刻：同一毫秒里解析两次也分得清
            if len(_ips) > IPS_KEPT:  # 地址换得勤的名字日积月累：放行早就过期的那些，名字也不必记着了
                for ip in [ip for ip, by in _ips.items() if max(by.values()) < t - _keep[0] * 1000]:
                    del _ips[ip]
            triples = {(ip, lo, hi) for ip in ips for lo, hi in _names[name]}
            nft(
                add_elements("l", "local4", triples) if local else add_elements("a", "allowed4", triples)
            )  # 先放行，再回答
    log(event="dns_allow", name=name, ips=ips)
    return ans


def serve_dns(s: socket.socket) -> None:
    """一条询问一个线程（向上游问要等）。同时在办的有上限：超出的丢掉，执行环境里的解析器自己会重问。
    哪一条办砸了只丢那一条：转发器要一直在，它不在了执行环境里所有的名字都解析不了。"""
    slots = threading.BoundedSemaphore(LOOKUPS)

    def one(msg: bytes, peer: Any) -> None:
        try:
            out = resolve(msg)
            if out is not None:
                s.sendto(out, peer)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
            log(event="dns_fault", err=type(e).__name__)
        finally:
            slots.release()

    while True:
        try:
            msg, peer = s.recvfrom(4096)
        except OSError:
            continue
        if not slots.acquire(blocking=False):
            continue
        try:
            threading.Thread(target=one, args=(msg, peer), daemon=True).start()
        except RuntimeError:  # 线程起不出来（进程数到顶了）
            slots.release()


# ---------- 控制口 ----------


def apply(req: dict[str, Any]) -> dict[str, Any]:
    """换整张放行表。还在表里的名字，已经解析出的地址接着放行（连接不断）；不在表里了的，地址当场撤掉，
    建着的连接随之不通。整个更换是一次原子提交。端口可以是一个数，也可以是 [低, 高]；
    写明地址的规则是 [地址, 端口] 或 [地址, 低, 高]。"""
    names = {str(k).lower().rstrip("."): spans(v) for k, v in dict(req.get("names") or {}).items()}
    static = set()
    for row in req.get("static") or []:
        (span,) = spans([row[1] if len(row) == 2 else list(row[1:])])
        static.add((str(ipaddress.IPv4Address(row[0])), *span))
    local = {str(n).lower().rstrip(".") for n in req.get("local") or []}
    reserved = sorted({int(p) for p in req.get("reserved") or []})
    # 宿主的地址：自己从路由表与名字里认出来的，加上执行层告诉的（接着的每张网络在宿主那一头的地址）
    hosts = host_addrs() | {str(ipaddress.IPv4Address(str(x))) for x in req.get("hosts") or []}
    with _LOCK:
        was_sets = set(_span_sets)
        _names.clear()
        _names.update(names)
        _local.clear()
        _local.update(local)
        _private_ok.clear()
        _private_ok.update(str(n).lower().rstrip(".") for n in req.get("private_ok") or [])
        _static.clear()
        _static.update(static)
        for ip in list(_ips):
            _ips[ip] = {n: t for n, t in _ips[ip].items() if n in names}
            if not _ips[ip]:
                del _ips[ip]
        for n in [n for n in _latest if n not in names]:
            del _latest[n]
        kept = {(ip, lo, hi, n in local) for ip, by in _ips.items() for n in by for lo, hi in names[n]}
        script = "".join(f"flush set inet egress {x}\n" for x in ("hard4", "reserved", "local4", "static4", "allowed4"))
        script += span_rules(names, local, static)
        script += f"add element inet egress hard4 {{ {', '.join([HARD, *sorted(hosts)])} }}\n"
        if reserved:
            script += f"add element inet egress reserved {{ {', '.join(map(str, reserved))} }}\n"
        script += add_elements("s", "static4", static)
        script += add_elements("l", "local4", {(ip, lo, hi) for ip, lo, hi, is_local in kept if is_local})
        script += add_elements("a", "allowed4", {(ip, lo, hi) for ip, lo, hi, is_local in kept if not is_local})
        ok = nft(script)
        if not ok:  # 整个提交没有装上：内核里还是原来那些集合
            _span_sets.clear()
            _span_sets.update(was_sets)
    log(event="set", names=len(names), static=len(static), hosts=sorted(hosts), ok=ok)
    return {"ok": ok, "names": len(names), "static": len(static), "hosts": sorted(hosts)}


_SPAN = re.compile(r"(\d+)(ms|d|h|m|s)")
_ELEM = re.compile(r"(\d+\.\d+\.\d+\.\d+) \. (\d+)[^,}]*?expires (\w+)")
_UNIT = {"d": 86_400_000, "h": 3_600_000, "m": 60_000, "s": 1000, "ms": 1}


def list_set(set_name: str) -> str:
    """`nft list set` 的输出（读不到时是空的）。单独一个函数：不在网关里跑的测试换成替身。"""
    p = subprocess.run(["nft", "list", "set", "inet", "egress", set_name], capture_output=True)
    return p.stdout.decode("utf-8", "replace")


def last_seen(set_name: str) -> list[tuple[str, int, int]]:
    """集合里每个「地址 . 端口」最近一次被碰到的时刻（毫秒）。集合的元素每碰一次就把寿命续满，
    所以 最近一次 = 读的那一刻 −（满寿命 − 还剩的寿命）。不带 -n：那样剩余寿命才写到毫秒。
    “读的那一刻”取列完之后的钟点，算出来的只会比实际晚，不会早：宁可多记，不漏记。"""
    text = list_set(set_name)
    now, out = now_ms(), []
    for ip, port, left in _ELEM.findall(text):
        left_ms = sum(int(n) * _UNIT[u] for n, u in _SPAN.findall(left))
        out.append((ip, int(port), now - (SEEN_S * 1000 - left_ms)))
    return out


def name_of(ip: str, port: int) -> str:
    """这个地址是替哪个名字放行的：最近一次解析出它、并且放行了这个端口的那个名字。认不出就给地址本身。"""
    by = [(t, n) for n, t in _ips.get(ip, {}).items() if any(lo <= port <= hi for lo, hi in _names.get(n, []))]
    return max(by)[1] if by else ip


def known(ip: str) -> str:
    """被拒的连接报给人看时：这个地址是某个放行的名字现在解析出来的，就写名字（放行的是它的别的端口）。
    名字后来换了地址、最近一次解析里已经没有它的，写地址本身：旧地址到期被拒时写名字，读的人会以为名字不通。"""
    by = [(t, n) for n, t in _ips.get(ip, {}).items() if ip in _latest.get(n, frozenset())]
    return max(by)[1] if by else ip


def collapse(pairs: set[tuple[str, int]], suffix: str = "") -> list[str]:
    """「名字, 端口」写成给人看的一行行。同一个名字上连着的三个以上端口并成 `名字:低-高`：
    把一台主机从头扫到尾是常有的事，不并的话一条命令的访问摘要有几万行。"""
    by: dict[str, list[int]] = {}
    for host, port in pairs:
        by.setdefault(host, []).append(port)
    out = []
    for host in sorted(by):
        ports = sorted(by[host])
        i = 0
        while i < len(ports):
            j = i
            while j + 1 < len(ports) and ports[j + 1] == ports[j] + 1:
                j += 1
            if j - i >= 2:
                out.append(f"{host}:{ports[i]}-{ports[j]}{suffix}")
            else:
                out += [f"{host}:{p}{suffix}" for p in ports[i : j + 1]]
            i = j + 1
    return out


def seen(req: dict[str, Any]) -> dict[str, Any]:
    """since（毫秒）之后：新建过的放行连接、被拒的连接（UDP 的带 /udp）、被拒的名字。时刻读得到毫秒，
    多留的 SLACK_MS 只是盖住“列出集合”本身花的时间。连着的端口并成一段。"""
    since = int(req.get("since", 0)) - SLACK_MS
    with _LOCK:
        allowed = collapse({(name_of(ip, p), p) for ip, p, t in last_seen("seen4") if t >= since})
        denied = collapse({(known(ip), p) for ip, p, t in last_seen("denied4") if t >= since})
        denied += collapse({(known(ip), p) for ip, p, t in last_seen("deniedu4") if t >= since}, "/udp")
        names = sorted({n for t, n in _denied_names if t >= since})
    return {"ok": True, "allowed": allowed, "denied": denied, "denied_names": names}


def handle(line: bytes) -> dict[str, Any]:
    try:
        req = json.loads(line)
        op = req.get("op")
        if op == "ping":
            return {"ok": True, "version": VERSION}
        if op == "set":
            return apply(req)
        if op == "seen":
            return seen(req)
        return {"ok": False, "error": f"不认识的操作 {op!r}"}
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}


def serve_ctl(path: str) -> None:
    if os.path.exists(path):
        os.unlink(path)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(path)
    os.chmod(path, 0o600)
    s.listen(16)
    while True:
        conn, _ = s.accept()
        with conn:
            try:
                conn.settimeout(10)
                buf = b""
                while not buf.endswith(b"\n") and len(buf) < 1 << 20:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                conn.sendall(json.dumps(handle(buf), ensure_ascii=False).encode() + b"\n")
            except OSError:
                continue


def main(argv: list[str]) -> int:
    cfg = json.loads(argv[2]) if len(argv) > 2 else {}
    _keep[0] = int(cfg.get("keep_s") or KEEP_S)
    if not nft(rules(_keep[0])):
        return 1
    _resolvers[:] = [str(x) for x in cfg["resolvers"]] if cfg.get("resolvers") is not None else ext_resolvers()
    dns = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dns.bind(("127.0.0.1", 53))
    threading.Thread(target=serve_dns, args=(dns,), daemon=True).start()
    log(event="ready", resolvers=_resolvers)
    serve_ctl(str(cfg.get("sock", "/run/pdgw.sock")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
