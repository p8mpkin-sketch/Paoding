"""在执行环境里跑的探针（核对用，不是实现）：逐项试出口网关该放的放没放、该拦的拦没拦。
用法：python probe.py <没放行的那台主机的地址> <宿主在网桥上的地址>"""

import http.client
import http.server
import socket
import sys
import threading
import urllib.request


def get(url):
    try:
        return "OK " + urllib.request.urlopen(url, timeout=4).read().decode().strip()
    except (OSError, ValueError, http.client.HTTPException) as e:
        return "FAIL " + (str(getattr(e, "reason", e)))[:60]


def tcp(ip, port):
    try:
        socket.create_connection((ip, port), timeout=4).close()
        return "OK"
    except OSError as e:
        return "FAIL " + str(e)[:50]


def resolve(n):
    try:
        return "OK " + socket.gethostbyname(n)
    except OSError as e:
        return "FAIL " + str(e)[:50]


web2, hostgw = sys.argv[1], sys.argv[2]
print("1 解析放行的名字 v16web           :", resolve("v16web"))
print("1 连放行的 名字:端口 v16web:8080   :", get("http://v16web:8080/index.html"))
print("3 放行的名字、没放行的端口 :9090   :", get("http://v16web:9090/index.html"))
print("2 解析没放行的名字 v16web2        :", resolve("v16web2"))
print("2 按地址直连没放行的主机          :", tcp(web2, 8080))
print("4 直接问容器引擎自带的解析器      :", end=" ")
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    q = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07v16web2\x00\x00\x01\x00\x01"
    s.sendto(q, ("127.0.0.11", 53))
    print("LEAK", len(s.recvfrom(512)[0]))
except OSError as e:
    print("FAIL", str(e)[:40])
print("4 直接问外面的解析器（按地址）    :", end=" ")
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    s.sendto(q, (web2, 53))
    print("sent;", end=" ")
    s.recvfrom(512)
    print("LEAK")
except OSError as e:
    print("FAIL", str(e)[:40])
print("9 宿主在网桥上的地址（别的服务）  :", tcp(hostgw, 18999))
print("5 给自己的套接字打放行标记        :", end=" ")
try:
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, 36, 0x70616F)
    print("LEAK")
except OSError as e:
    print("FAIL", str(e)[:40])
print("  本机回环上自己起的服务          :", end=" ")
srv = http.server.HTTPServer(("127.0.0.1", 7777), http.server.SimpleHTTPRequestHandler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
print(tcp("127.0.0.1", 7777))
