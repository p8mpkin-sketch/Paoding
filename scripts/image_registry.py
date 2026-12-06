"""执行环境的镜像登记（执行模型重做 17 §6.3；变更表 006 第十七节）。

- 基础规格名 → 镜像：组装配置的 executor.bases，缺省 basic: python:3.12-slim、full: paoding-full:1，配置里写的
  逐项盖上去（只写 basic 不会把 full 丢掉）。
- 做完模型的题起在 executor.continuous_base 上，缺省 full。写 basic 即撤回：开题回到模板缺省（basic@1），
  与这一份之前逐字相同。只对之后开的题起作用：已经开在 full 上的题照旧起开题时那一版。
- 起草时查一次那个镜像此刻的摘要（docker image inspect 的 Id），开题批次里 env 写
  {base: full, baseline_ref: full@sha256:<摘要>}；适配层按摘要起，起的就是开题时那一版（paoding-full:1 后来指向
  新建的一版，这道题不跟着换）。
- 镜像不在（没建）：这一次开在模板缺省上，日志记一条（状态变了才记），/healthz 的执行层一项照实写。建好之后下一次
  起草就用上，不用重启。
- 处境里那句清单从实际起的镜像里读：镜像自己带的 /etc/paoding/<名>/ 下的两份清单（apt.txt、pip.txt，建镜像时
  拷进去的）与 manifest.txt 的系统一节。按镜像的 Id 缓存。没有清单文件的镜像（basic）不写。
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

LOG = logging.getLogger("stack")

TEMPLATE_BASE = "basic"  # 起草模板的缺省基础规格（qicao kaiti.d/intake.yaml 的 defaults.env）
DEFAULT_BASES = {"basic": "python:3.12-slim", "full": "paoding-full:1"}
CONTINUOUS_BASE = "full"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# 镜像里那份清单：系统一节（manifest.txt 里 [system] 到下一节之间）、系统包与库（建镜像时拷进去的两份清单原文）
LIST_CMD = (
    'd=$(ls -d /etc/paoding/*/ 2>/dev/null | head -n 1); [ -n "$d" ] || exit 0; '
    'echo "[system]"; sed -n "/^\\[system\\]/,/^\\[/{/^\\[/d;p;}" "${d}manifest.txt" 2>/dev/null; '
    'echo "[apt]"; cat "${d}apt.txt" 2>/dev/null; echo "[pip]"; cat "${d}pip.txt" 2>/dev/null; true'
)

Run = Callable[..., subprocess.CompletedProcess]


def _docker(run: Run, *args: str, timeout: float) -> str | None:
    try:
        r = run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def note_of(listing: str) -> str:
    """镜像里那份清单 → 处境里的一句话：系统、系统包、库，只取名字（注释与空行去掉），版本全表用 env 看。"""
    parts: dict[str, list[str]] = {}
    cur: list[str] | None = None
    for line in listing.splitlines():
        m = re.fullmatch(r"\[(\w+)\]", line.strip())
        if m:
            cur = parts.setdefault(m.group(1), [])
            continue
        item = line.split("#", 1)[0].strip()
        if cur is not None and item:
            cur.append(item)
    out = []
    if parts.get("system"):
        out.append("、".join(parts["system"]))
    if parts.get("apt"):
        out.append("系统包 " + "、".join(parts["apt"]))
    if parts.get("pip"):
        out.append("装进系统 python 的库 " + "、".join(parts["pip"]))
    return "；".join(out)


class Images:
    """组装根的镜像登记：做完模型的题开在哪一版上（起草服务问），实际起的镜像装了什么（适配层的处境问）。"""

    def __init__(
        self,
        bases: Mapping[str, Any],
        continuous_base: str = CONTINUOUS_BASE,
        run: Run = subprocess.run,
        ttl_s: float = 5.0,
    ) -> None:
        if continuous_base not in bases:
            raise ValueError(f"executor.continuous_base 写的 {continuous_base!r} 没有在 executor.bases 里登记")
        self.bases, self.continuous_base, self.run, self.ttl_s = dict(bases), continuous_base, run, ttl_s
        self._lock = threading.Lock()
        self._last: tuple[float, dict[str, str] | None] | None = None
        self._state: dict[str, Any] = {"base": continuous_base}
        self._notes: dict[str, str] = {}

    def image_id(self, ref: str) -> str | None:
        """镜像此刻的 Id（sha256:<64 位>）；不在、查不了即 None。"""
        out = _docker(self.run, "image", "inspect", "-f", "{{.Id}}", ref, timeout=15)
        iid = (out or "").strip()
        if re.fullmatch(r"[0-9a-f]{64}", iid):  # 有的容器服务不带前缀
            iid = "sha256:" + iid
        return iid if DIGEST.fullmatch(iid) else None

    def continuous_env(self) -> dict[str, str] | None:
        """做完模型的题这一次开在哪：{base, baseline_ref}（带此刻的镜像摘要）；撤回到 basic 或镜像不在即 None
        （起草用模板缺省）。几秒内的重复询问用上一次的结果（一次起草会问好几次）。"""
        with self._lock:
            now = time.monotonic()
            if self._last is not None and now - self._last[0] < self.ttl_s:
                return self._last[1]
            env = self._resolve()
            self._last = (now, env)
            return env

    def _resolve(self) -> dict[str, str] | None:
        name = self.continuous_base
        if name == TEMPLATE_BASE:
            return None
        ref = str(self.bases[name])
        iid = self.image_id(ref)
        state: dict[str, Any] = {"base": name, "image": ref}
        state.update({"digest": iid} if iid else {"missing": True, "using": TEMPLATE_BASE})
        if state != self._state:
            if iid:
                LOG.info("做完模型的题开在 %s（%s，摘要 %s）", name, ref, iid)
            else:
                LOG.warning(
                    "做完模型的题缺省开在 %s（%s），但这台机器上没有这个镜像：先开在 %s。建镜像见 scripts/images/%s/"
                    "Dockerfile 的说明；不要它就在组装配置里写 executor.continuous_base: %s",
                    name,
                    ref,
                    TEMPLATE_BASE,
                    name,
                    TEMPLATE_BASE,
                )
            self._state = state
        return {"base": name, "baseline_ref": f"{name}@{iid}"} if iid else None

    @property
    def state(self) -> dict[str, Any]:
        """/healthz 读：做完模型的题开在哪个基础规格上、对应的镜像与摘要；镜像不在时写明这会儿开在哪。"""
        return dict(self._state)

    def note(self, image: str) -> str:
        """实际起的镜像（摘要或名字）装了什么，一句话；没有清单文件、读不到即空。按镜像的 Id 缓存。"""
        iid = image if DIGEST.fullmatch(image) else self.image_id(image)
        if iid is None:
            return ""
        if iid not in self._notes:
            out = _docker(
                self.run, "run", "--rm", "--network", "none", "--entrypoint", "sh", iid, "-c", LIST_CMD, timeout=120
            )
            if out is None:  # 起不来、读不到：这一次不写，下一次再读
                LOG.warning("读不到镜像 %s 里的清单，处境里这一次不写镜像清单", iid)
                return ""
            self._notes[iid] = note_of(out)
        return self._notes[iid]
