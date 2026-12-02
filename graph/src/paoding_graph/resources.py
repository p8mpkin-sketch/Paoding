"""资源种类登记表（§3.1.2 画像推导、§3.6.2 授权编译）的单一事实源。

内核不理解 resource 的含义，只需要知道它是否 external（画像的信息轴：有 external 资源 → partial）。
执行层的资源种类插件按同一张表实现编译行为，CI 测试断言两边的键集合一致；画像与编译不得各持一份。

- net：网络地址。题目环境在本机之外或可能变化，算外部资源（§6.1 走查：目标环境在题目之外的题画像为 partial）。
- workspace：本题工作区，只读写自己的文件，信息完整（§6.4 走查：只有 workspace 的题为 complete）。
- host：跑全栈的那台电脑的回环上的一个 TCP 端口（设计 docs/design/host-loopback/ §2）。那上面的服务在题目之外、
  可能变化，算外部资源。与 net 分开登记：net 的通配风险行、练习道信封的资源清单、只读白名单都按种类匹配，
  因此天然碰不到它。种类一旦登记不能删：事件只追加，旧事件重放时要认得。
"""

RESOURCE_EXTERNAL: dict[str, bool] = {
    "net": True,
    "workspace": False,
    "host": True,
}


def external_resources() -> frozenset[str]:
    return frozenset(k for k, ext in RESOURCE_EXTERNAL.items() if ext)


# 运行时扩权（设计 docs/design/runtime-grants/ §4.1）：申请里的 pattern 与 actions 在写入时就要能被执行层编译，
# 否则批下来的规则在起沙箱时才报错。形状与执行层插件一致（net 的 host:port 端口必须写明，异议 006 第 1 项；
# 动作只有 connect 有执行手段）；workspace 每题开题即有，不经申请。
# 只读白名单（地图 Q36）能自动批的动作：每种资源只列不改外部状态的那些。net 今天只有 connect 一个动作，
# 它是“连上去读”；以后加了会写的动作（如提交端点），不进这张表，命中白名单也照样出卡。
# host 不在这张表里，也不许加：TCP 层没有“只读”，连上本机服务就能调它的全部接口，包括会写的（host-loopback §5.1）。
READONLY_ACTIONS: dict[str, frozenset[str]] = {"net": frozenset({"connect"})}

_PORT = r"(?:6553[0-5]|655[0-2]\d|65[0-4]\d{2}|6[0-4]\d{3}|[1-5]\d{4}|[1-9]\d{0,3})"

RESOURCE_REQUESTABLE: dict[str, tuple[str, frozenset[str]]] = {
    "net": (rf"^[^\s:/*?\[\]]+:{_PORT}$", frozenset({"connect"})),
    # 只有一种规范写法 127.0.0.1:<端口>，不做端口改写；别的写法（localhost、127.x、::1）由申请工具归一成它
    "host": (rf"^127\.0\.0\.1:{_PORT}$", frozenset({"connect"})),
}

# 形状对、但该用另一种资源登记的 pattern：资源 → (正则, 提示)。命中即拒，提示原样给申请方。
# net 的主机部分是回环字面量时指的是跑全栈的那台电脑，要登记成 host：否则同一个服务有两种登记法，
# 其中一种没有执行手段，还会被 net 的通配风险行与两种白名单带上（host-loopback §2.1）。
RESOURCE_MISFILED: dict[str, tuple[str, str]] = {
    "net": (
        r"(?i)^(?:localhost|127(?:\.\d{1,3}){3}|host\.docker\.internal|0\.0\.0\.0|::1|ip6-localhost|ip6-loopback):",
        "回环地址指用户的电脑，不能登记成 net；改用资源 host，pattern 写 127.0.0.1:<端口>",
    ),
}

# 只许人批的资源种类：练习道信封与只读白名单这两种确定性的自动批准都不认它，哪怕信封的资源清单里写了它、
# 风险表给了 r0（host-loopback §5.1：v1 不提供任何让 host 自动批准的办法）。
RESOURCE_HUMAN_ONLY: frozenset[str] = frozenset({"host"})

# 缺省不接受申请的资源种类（设置层按开关去掉）：登记了、能重放，但这台部署还没打开。
RESOURCE_OPT_IN: frozenset[str] = frozenset({"host"})
