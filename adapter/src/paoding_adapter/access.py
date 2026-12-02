"""访问申请的规则怎么写（docs/design/host-loopback/ §2.1、§8）：把模型或立项单给的 host:port 变成一条规则。

回环地址指跑全栈的那台电脑，登记成资源 host，规范写法只有 127.0.0.1:<端口>；其余地址登记成 net，原样。
归一是纯字面规则：只看写法，不解析名字、不连任何地方，模型不参与判断。
"""

from __future__ import annotations

import re
from typing import Any

HOST_ALIAS = "host.docker.internal"  # 沙箱里宿主的别名：闸门在沙箱网络上顶着它，原地址用不了时的退路
_LOOPBACK = re.compile(
    r"^(?:localhost|127(?:\.\d{1,3}){3}|host\.docker\.internal|ip6-localhost|ip6-loopback|\[::1\]):([1-9]\d{0,4})$",
    re.IGNORECASE,
)


def loopback_port(target: str) -> int | None:
    """target 是回环写法（localhost:P、127.x.x.x:P、host.docker.internal:P、[::1]:P）时返回端口，否则 None。"""
    m = _LOOPBACK.match(target.strip())
    if m is None or not 0 < int(m.group(1)) < 65536:
        return None
    return int(m.group(1))


def rule_for(target: str) -> dict[str, Any]:
    """申请这个 host:port 要提的规则（不含风险：风险由图服务查表）。"""
    port = loopback_port(target)
    if port is not None:
        return {"resource": "host", "pattern": f"127.0.0.1:{port}", "actions": ["connect"]}
    return {"resource": "net", "pattern": target, "actions": ["connect"]}
