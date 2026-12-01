#!/usr/bin/env bash
# 设计稿 17 §16 的真机核对（容器这一半：第 2、3、4、5、8 条，外加工作区属主）。
# 用法：bash tests/verify16/check_docker.sh   # 约 4 分钟；只建名字以 v16 开头的容器与网络，结束时全部删掉
# 同一时刻只跑一份：两份会互相删对方的容器。第 8 条的长版另有 soak.py（它用的容器名不同，可以同时跑）。
# 要求：docker 可用，能拉 python:3.12-slim 与 nicolaka/netshoot，能上公网（包源那几项要用）。
# 它不读、不挂你机器上的任何目录，只用一个临时目录。把整段输出贴回来即可。
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
PY=${PY_IMAGE:-python:3.12-slim}; NS=${NS_IMAGE:-nicolaka/netshoot}
T=$(mktemp -d); chmod 755 "$T"
CAPS="--cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --cap-add FSETID --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges"
clean() { for c in v16gw v16sb v16web v16web2 v16t4 v16bg; do docker rm -f $c >/dev/null 2>&1; done; docker network rm v16out >/dev/null 2>&1; rm -rf "$T" 2>/dev/null; }
trap clean EXIT; clean; T=$(mktemp -d); chmod 755 "$T"
say() { printf '\n== %s\n' "$*"; }
ms() { python3 -c 'import time;print(int(time.time()*1000))' 2>/dev/null || date +%s000; }

say "环境"; uname -sm; docker version --format 'docker {{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}'; docker info --format 'cgroup v{{.CgroupVersion}}; {{.OperatingSystem}}; userns={{range .SecurityOptions}}{{.}} {{end}}'
docker pull -q $PY >/dev/null; docker pull -q $NS >/dev/null

say "第 4 条：停再起之后，系统目录里的文件、工作区、/tmp 都在；后台进程没了"
mkdir -p "$T/ws4"; chmod 777 "$T/ws4"
docker run -d --name v16t4 --init -v "$T/ws4":/workspace $PY sleep infinity >/dev/null
docker exec v16t4 sh -c 'mkdir -p /opt/sys && echo sys > /opt/sys/marker && echo ws > /workspace/f && echo tmp > /tmp/t && (nohup sleep 9999 >/dev/null 2>&1 &)'
a=$(ms); docker stop v16t4 >/dev/null; b=$(ms); docker start v16t4 >/dev/null; c=$(ms)
echo "stop $((b-a)) ms, start $((c-b)) ms（带 --init；不带时 stop 要等满 10 秒）"
docker exec v16t4 sh -c 'echo "系统目录: $(cat /opt/sys/marker 2>&1)  工作区: $(cat /workspace/f 2>&1)  /tmp: $(cat /tmp/t 2>&1)"; if grep -q "sleep.999[9]" /proc/[0-9]*/cmdline 2>/dev/null; then echo "后台进程: 还在"; else echo "后台进程: 没了"; fi'
docker rm -f v16t4 >/dev/null

say "第 2、3 条：出口网关（执行环境加入网关的网络命名空间；网关装规则、答名字）"
docker network create v16out >/dev/null
docker run -d --name v16web --network v16out $PY sh -c 'mkdir /w && cd /w && echo hello-web > index.html && (python -m http.server 9090 >/dev/null 2>&1 &) ; python -m http.server 8080' >/dev/null
docker run -d --name v16web2 --network v16out $PY sh -c 'mkdir /w && cd /w && echo hello-web2 > index.html && python -m http.server 8080' >/dev/null
CFG='{"allow": {"v16web": [8080], "deb.debian.org": [80, 443], "pypi.org": [443], "files.pythonhosted.org": [443]}, "upstream": "127.0.0.11"}'
docker run -d --name v16gw --network v16out --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges --sysctl net.netfilter.nf_conntrack_acct=1 -v "$HERE/gw.py":/gw.py:ro $NS python3 -u /gw.py "$CFG" >/dev/null
for i in $(seq 1 30); do docker logs v16gw 2>&1 | grep -q '"ready"' && break; sleep 0.5; done
docker logs v16gw 2>&1 | grep -q '"ready"' && echo "网关就绪" || { echo "网关没起来："; docker logs v16gw 2>&1 | tail -5; }
printf 'nameserver 127.0.0.1\noptions ndots:0\n' > "$T/resolv.conf"; mkdir -p "$T/ws"; chmod 777 "$T/ws"
docker run -d --name v16sb --init --network container:v16gw --user 0 $CAPS -v "$T/resolv.conf":/etc/resolv.conf:ro -v "$T/ws":/workspace -v "$HERE/probe.py":/probe.py:ro $PY sleep infinity >/dev/null
WEB2=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' v16web2)
HGW=$(docker network inspect -f '{{(index .IPAM.Config 0).Gateway}}' v16out)
docker exec v16sb python /probe.py "$WEB2" "$HGW"
echo "-- 同一个网络命名空间里、同样的能力集，试着改规则（每一行都该是拒绝）"
docker run --rm --network container:v16gw --user 0 $CAPS $NS sh -c 'nft flush ruleset 2>&1 | head -1; iptables -F 2>&1 | head -1; ip route add 1.2.3.0/24 dev eth0 2>&1 | head -1; ip link set eth0 down 2>&1 | head -1'

say "第 5 条：管理员身份、缩减的能力集，经网关从真的包源装系统包与 pip 包（要公网）"
docker exec v16sb sh -c 'echo "uid=$(id -u) CapEff=$(grep CapEff /proc/self/status | cut -f2) NoNewPrivs=$(grep NoNewPrivs /proc/self/status | cut -f2)"'
docker exec v16sb sh -c 'apt-get update -q >/tmp/u.log 2>&1; echo "apt-get update rc=$?"; grep -i -m3 "err\|fail\|denied" /tmp/u.log; apt-get install -y -q --no-install-recommends curl git >/tmp/i.log 2>&1; echo "apt-get install curl git rc=$?"; grep -i -m5 "^E:\|denied\|not permitted\|warn" /tmp/i.log; curl --version 2>&1 | head -1'
docker exec v16sb sh -c 'python -m venv /workspace/.venv && /workspace/.venv/bin/pip install -q --disable-pip-version-check pycryptodome >/tmp/p.log 2>&1; echo "pip install rc=$?"; tail -2 /tmp/p.log; /workspace/.venv/bin/python -c "import Crypto; print(\"import ok\", Crypto.__version__)" 2>&1'
docker exec v16sb sh -c 'curl -s -m 6 -o /dev/null -w "不在名单里的公网站点 example.com: http %{http_code}\n" https://example.com 2>&1 || echo "不在名单里的公网站点 example.com: 连不上（对）"'
echo "-- 不该做得到的（每一行都该是拒绝）"
docker exec v16sb sh -c 'mount -t tmpfs none /mnt 2>&1 | head -1; mknod /tmp/blk b 8 0 2>&1 | head -1; unshare -n true 2>&1 | head -1; chroot / true 2>&1 | head -1'
echo "-- 网关记下的被拦目的地"; docker exec v16gw nft list set inet egress denied4 2>&1 | tr -s ' \t\n' ' ' | sed 's/.*elements = //' | cut -c1-400
echo "-- 网关放行过的地址数（包源背后的地址会有好几个）"; docker exec v16gw nft list set inet egress allowed4 2>&1 | grep -o '[0-9.]* \. [0-9]*' | wc -l
echo "-- 连接跟踪里的字节计数（二期访问账要用）"; docker exec v16gw sh -c 'cat /proc/sys/net/netfilter/nf_conntrack_acct; conntrack -L 2>/dev/null | grep -m1 "bytes="' | cut -c1-200

say "工作区属主：执行环境里建的文件，会话后端那个用户改不改得动"
docker exec v16sb sh -c 'echo "docker exec 里的 umask：$(umask)（跟着容器服务的进程走，不一定是 0022）"; umask 022; echo by-env > /workspace/env.txt; ls -ln /workspace/env.txt'
docker run --rm --user 1000:1000 -v "$T/ws":/workspace $PY sh -c 'echo x >> /workspace/env.txt 2>&1 && echo "另一个用户：改得动" || echo "另一个用户：改不动"'
docker exec v16sb sh -c 's=$(date +%s%N); find /workspace -xdev -user 0 -exec chown -h 1000:1000 {} + ; e=$(date +%s%N); echo "把属主改回去：$(find /workspace -xdev | wc -l) 个文件，$(( (e-s)/1000000 )) ms"'
docker run --rm --user 1000:1000 -v "$T/ws":/workspace $PY sh -c 'echo x >> /workspace/env.txt 2>&1 && echo "改回之后：改得动" || echo "改回之后：改不动"'

say "网关死掉、执行环境还活着：应当断网"
docker kill v16gw >/dev/null; sleep 1
docker exec v16sb python -c "
import socket
for ip,p in (('$WEB2',8080),('$HGW',18999)):
    try: socket.create_connection((ip,p),timeout=3).close(); print(ip,p,'连上了（不对）')
    except Exception as e: print(ip,p,'连不上（对）',str(e)[:40])
"
say "休眠再唤醒：先起网关再起执行环境"
docker stop -t 1 v16sb >/dev/null; docker start v16gw >/dev/null; sleep 3; docker start v16sb >/dev/null && docker exec v16sb python /probe.py "$WEB2" "$HGW" 2>&1 | head -3

say "第 8 条（短版，${SOAK_MIN:-3} 分钟）：容器外持续读一条吵的命令和一条安静的命令"
docker run -d --name v16bg --init $PY sleep infinity >/dev/null
python3 - "${SOAK_MIN:-3}" <<'PYEOF'
import subprocess, sys, threading, time, resource
MIN = int(sys.argv[1]); out = {}
chatty = f"import sys,time\nt0=time.time()\nn=0\nwhile time.time()-t0<{MIN*60}:\n  for _ in range(1000):\n    sys.stdout.write('%019d '%n+'x'*79+'\\n'); n+=1\n  sys.stdout.flush(); time.sleep(0.1)\nsys.stdout.write('END %d\\n'%n)"
quiet = f"import time\ntime.sleep({MIN*60-5}); print('END', flush=True)"
def run(name, code):
    p = subprocess.Popen(["docker", "exec", "v16bg", "python", "-u", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
    total, tail = 0, b""
    while True:
        b = p.stdout.read(65536)
        if not b: break
        total += len(b); tail = (tail + b)[-200:]
    out[name] = (p.wait(), total, (tail.decode("utf-8", "replace").splitlines() or [""])[-1])
ts = [threading.Thread(target=run, args=("chatty", chatty)), threading.Thread(target=run, args=("quiet", quiet))]
[t.start() for t in ts]; [t.join() for t in ts]
rc, total, last = out["chatty"]; n = int(last.split()[1]) if last.startswith("END") else -1
print(f"吵的：rc={rc} 收到 {total} 字节，应收 {n*100+len(last)+1}，{'一个字节不少' if total == n*100+len(last)+1 else '有出入'}")
print(f"安静的（中间 {MIN*60-5} 秒没有任何输出）：rc={out['quiet'][0]} 最后一行 {out['quiet'][2]!r}")
print(f"读的这个进程内存峰值 {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss} （Linux 是 KB，macOS 是字节）")
PYEOF
say "完"
