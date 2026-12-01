"""资源种类登记表（§3.1.2 画像推导、§3.6.2 授权编译）的单一事实源。

内核不理解 resource 的含义，只需要知道它是否 external（画像的信息轴：有 external 资源 → partial）。
执行层的资源种类插件按同一张表实现编译行为，CI 测试断言两边的键集合一致；画像与编译不得各持一份。

- net：网络地址。题目环境在本机之外或可能变化，算外部资源（§6.1 走查：目标环境在题目之外的题画像为 partial）。
- workspace：本题工作区，只读写自己的文件，信息完整（§6.4 走查：只有 workspace 的题为 complete）。
"""

import re

RESOURCE_EXTERNAL: dict[str, bool] = {
    "net": True,
    "workspace": False,
}


def external_resources() -> frozenset[str]:
    return frozenset(k for k, ext in RESOURCE_EXTERNAL.items() if ext)


# 运行时扩权（设计 docs/design/runtime-grants/ §4.1）：申请里的 pattern 与 actions 在写入时就要能被执行层编译，
# 否则批下来的规则在起沙箱时才报错。形状与执行层插件一致（net 的 host:port 端口必须写明，异议 006 第 1 项；
# 动作只有 connect 有执行手段）；workspace 每题开题即有，不经申请。
# 只读白名单（地图 Q36）能自动批的动作：每种资源只列不改外部状态的那些。net 今天只有 connect 一个动作，
# 它是“连上去读”；以后加了会写的动作（如提交端点），不进这张表，命中白名单也照样出卡
READONLY_ACTIONS: dict[str, frozenset[str]] = {"net": frozenset({"connect"})}

_HOST = r"[^\s:/*?\[\]]+"
_PORT = r"(?:6553[0-5]|655[0-2]\d|65[0-4]\d{2}|6[0-4]\d{3}|[1-5]\d{4}|[1-9]\d{0,3})"

RESOURCE_REQUESTABLE: dict[str, tuple[str, frozenset[str]]] = {
    "net": (rf"^{_HOST}:{_PORT}$", frozenset({"connect"})),
}

# 体质修炼 006-8（docs/design/fenjue/17-exec-model.md §7.3）：规则的地址另有两种形状，盖一段端口的
# `主机:低-高` 与盖整台主机的 `主机:*`。主机必须是写明的一台（没有“所有主机”这一档），低小于高。
# 这两种只接受人写的（开题时的范围、人自己提的申请、人在扩权卡上把申请的端口改宽）；会话的申请与 Intent 的
# needs_scope 里出现即拒。只有做完模型的题上的任务级环境执行得了，所以也只在这种题上收，另有形状开关
# （Config.scope_spans）。形状与执行层 compile.split_target 一致，由执行层的测试逐条对过。
RESOURCE_SPANS: dict[str, str] = {
    "net": rf"^(?P<host>{_HOST}):(?:\*|(?P<lo>{_PORT})-(?P<hi>{_PORT}))$",
}
ALL_PORTS = (1, 65535)


def span_like(resource: str, pattern: str) -> bool:
    """看上去是端口段或整机通配（写得对不对另说）：这种资源有这两种形状，并且最后一个冒号之后是 * 或带连字符。"""
    _, sep, tail = pattern.rpartition(":")
    return resource in RESOURCE_SPANS and bool(sep) and (tail == "*" or "-" in tail)


def rule_target(resource: str, pattern: str) -> tuple[str, int, int] | None:
    """规则的地址 → (主机（小写）, 低, 高)；单个端口是低等于高。三种形状都不是时返回 None。"""
    one = RESOURCE_REQUESTABLE.get(resource)
    if one is not None and re.fullmatch(one[0], pattern):
        host, _, port = pattern.rpartition(":")
        return host.lower(), int(port), int(port)
    m = re.fullmatch(RESOURCE_SPANS.get(resource, r"(?!)"), pattern)
    if m is None:
        return None
    lo, hi = (int(m["lo"]), int(m["hi"])) if m["lo"] else ALL_PORTS
    return (m["host"].lower(), lo, hi) if lo < hi else None


def covers(wide: tuple[str, int, int], narrow: tuple[str, int, int]) -> bool:
    """同一台主机，并且 wide 的端口段包住 narrow 的。"""
    return wide[0] == narrow[0] and wide[1] <= narrow[1] and narrow[2] <= wide[2]
