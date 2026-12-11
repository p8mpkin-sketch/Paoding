"""对外契约接口。其它组件只许 import 本模块（ci/check_deps.py 强制）。"""

from typing import Any, Protocol

from . import (
    autopilot,  # noqa: F401  自动分派与轮转的纯函数（焚决 20 BJ1–BJ3）：评测台的离线模拟赛用同一份
    carry,  # noqa: F401  接续的纯函数（焚决 24）：评测台的边界探针投影的是同一份
    pool,  # noqa: F401  多题并行的钱池（焚决 26 QY6）：司南与工具宿主用同一份算法
)
from .activity import SEGMENT_MEDIA, ChainBroken, replay_segments  # noqa: F401
from .backend import (  # noqa: F401
    DRIVER_LIB_IN_CONTAINER,
    FAKE_CLI,
    CliBinding,
    driver_mounts,
    driver_program,
    fake_program,
)
from .container import (  # noqa: F401
    PROXY_PORT,
    RELAY_ALIAS,
    RELAY_SCRIPT,
    ContainerLauncher,
    LaunchError,
    UnixBridge,
    short_dir,
)
from .fakeupstream import FakeUpstream  # noqa: F401
from .keyring import KeyRing  # noqa: F401
from .mcp import ToolEndpoint  # noqa: F401
from .package import role_prompt, sub_brief, surface  # noqa: F401  模型开局看到的固定内容怎么拼：分量账与会话运行器共用
from .proxy import EndpointProxy, PriceTable, ProxyConfig  # noqa: F401
from .session import AdapterConfig, SessionRecord, SessionRunner, local_launcher  # noqa: F401
from .telemetry import FIELDS as TELEMETRY_FIELDS  # noqa: F401
from .telemetry import STACK as TELEMETRY_STACK  # noqa: F401
from .telemetry import Telemetry  # noqa: F401
from .tools import KB_READ_MAX, KB_SEARCH_MAX, KnowledgePort, tool_order, tool_schemas  # noqa: F401


class SessionPort(Protocol):
    """司南按租约启动会话的入口（§3.4.2）。一次调用 = 一个任务 = 一个租约；返回时租约已释放。

    实现方：SessionRunner。司南只读返回的 SessionRecord.status、release 与 tool_calls（故障退避），
    不读 Adapter 的内部状态。"""

    def run(
        self,
        pid: str,
        lease_id: str,
        *,
        statement: str,
        kits: list[Any] | None = None,
        focus: dict[str, Any] | None = None,
        sandbox_id: str | None = None,
    ) -> SessionRecord: ...
