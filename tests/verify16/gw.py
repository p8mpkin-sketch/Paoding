"""核对用的出口网关原型（不是实现）：同一个网络命名空间里装规则，名字解析转发器只答放行的名字并临时放行解析出的地址。
配置：{"allow": {"名字": [端口…]}, "static": [["地址", 端口]…], "upstream": "127.0.0.11"}"""

import json
import socket
import struct
import subprocess
import sys
import threading
import time

MARK = 0x70616F
cfg = json.loads(sys.argv[1])
ALLOW = {k.lower().rstrip("."): v for k, v in cfg["allow"].items()}
UP = (cfg.get("upstream", "127.0.0.11"), 53)


def log(**kw):
    kw["t"] = int(time.time() * 1000)
    sys.stdout.write(json.dumps(kw, sort_keys=True) + "\n")
    sys.stdout.flush()


def nft(script):
    p = subprocess.run(["nft", "-f", "-"], input=script.encode(), capture_output=True)
    if p.returncode:
        log(event="nft_error", err=p.stderr.decode()[:300])
    return p.returncode == 0


RULES = f"""
flush ruleset inet
table inet egress {{
  set allowed4 {{ type ipv4_addr . inet_service; flags timeout; }}
  set denied4 {{ type ipv4_addr . inet_service; flags dynamic,timeout; timeout 1h; size 4096; }}
  chain out {{
    type filter hook output priority 0; policy drop;
    meta mark {MARK} accept
    ip daddr 127.0.0.11 counter reject
    oifname "lo" accept
    ct state established,related accept
    ip daddr . tcp dport @allowed4 counter accept
    ip daddr . udp dport @allowed4 counter accept
    meta l4proto tcp add @denied4 {{ ip daddr . tcp dport }} counter reject with tcp reset
    meta l4proto udp add @denied4 {{ ip daddr . udp dport }} counter reject
    counter reject
  }}
  chain in {{
    type filter hook input priority 0; policy drop;
    iifname "lo" accept
    ct state established,related accept
  }}
}}
"""


def qname(msg):
    i, labels = 12, []
    while msg[i]:
        n = msg[i]
        labels.append(msg[i + 1 : i + 1 + n].decode("ascii", "replace"))
        i += 1 + n
    return ".".join(labels).lower(), i + 5  # 跳过结尾 0 与 qtype、qclass


def skip_name(msg, i):
    while True:
        n = msg[i]
        if n == 0:
            return i + 1
        if n & 0xC0:
            return i + 2
        i += 1 + n


def a_records(msg, i):
    out = []
    an = struct.unpack("!H", msg[6:8])[0]
    for _ in range(an):
        i = skip_name(msg, i)
        typ, _cls, ttl, rdlen = struct.unpack("!HHIH", msg[i : i + 10])
        i += 10
        if typ == 1 and rdlen == 4:
            out.append((socket.inet_ntoa(msg[i : i + 4]), ttl))
        i += rdlen
    return out


def refuse(msg):
    return msg[:2] + bytes([0x81, 0x85]) + msg[4:6] + b"\0\0\0\0\0\0" + msg[12:]


def serve():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 53))
    log(event="ready")
    while True:
        msg, peer = s.recvfrom(4096)
        try:
            name, qend = qname(msg)
        except (IndexError, ValueError, struct.error):  # 不成形的询问：不答
            continue
        ports = ALLOW.get(name)
        if ports is None:
            log(event="dns_deny", name=name)
            s.sendto(refuse(msg), peer)
            continue
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, MARK)
        u.settimeout(5)
        try:
            u.sendto(msg, UP)
            ans, _ = u.recvfrom(4096)
        except OSError as e:
            log(event="dns_error", name=name, err=type(e).__name__)
            s.sendto(refuse(msg), peer)
            continue
        finally:
            u.close()
        ips = a_records(ans, qend)
        if ips:
            els = ", ".join(f"{ip} . {p} timeout {max(ttl, 300)}s" for ip, ttl in ips for p in ports)
            nft(f"add element inet egress allowed4 {{ {els} }}")
        log(event="dns_allow", name=name, ips=[ip for ip, _ in ips])
        s.sendto(ans, peer)  # 先放行，再回答


nft(RULES) or sys.exit(1)
st = ", ".join(f"{ip} . {p} timeout 3650d" for ip, p in cfg.get("static", []))
if st:
    nft(f"add element inet egress allowed4 {{ {st} }}")
serve()
