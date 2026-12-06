"""对外契约接口。其它组件只许 import 本模块（ci/check_deps.py 强制）。"""

from .live import ADDR, LOCK, WriterBusy, WriterLock  # noqa: F401  组装根拿写者锁（运行中的全栈是数据目录唯一的写者）
