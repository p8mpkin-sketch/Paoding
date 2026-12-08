"""全栈里的设置层一角（宪章 03 §2、§5、§7，L1 第①个 PR）：设置存储与钥匙环的 HTTP 端点。

    GET    /v1/settings          {version, digest, settings}（不含密钥）
    PUT    /v1/settings          人的令牌；请求体 {base_digest, settings}；base_digest 不是当前摘要 → 409 stale_view
    GET    /v1/settings/log      变更日志（只追加）
    GET    /v1/keys              人的令牌；每个槽 {slot, set, fingerprint, set_at, source, env}，没有读回密钥的接口
    PUT    /v1/keys/{slot}       人的令牌；请求体 {key}；只进端点代理的钥匙环，不落盘
    DELETE /v1/keys/{slot}       清除一个槽，立即生效
    DELETE /v1/keys              全部锁定
    POST   /v1/models/test       人的令牌；请求体 {profile: {endpoint, model, key_slot, format?}}；按格式实际调一次
                                 （max_tokens=1），回 {ok, latency_ms, status?, code?, message?}；不改设置，不进账本

设置存储在 <home>/settings/：当前快照 settings.json 加只追加的 settings.log（每行一次变更：旧摘要、新摘要、
改了哪些键、谁、何时）。它不是题目日志，不进任何任务包；里面没有密钥（写入时拒绝形如密钥的键）。

生效（03 §5，D6）：单题硬顶只在开题时由图服务 validate 检查，所以上调、下调都只管之后开的题；全局硬顶交给
端点代理，立即生效。每次开题把当时的 (版本, 摘要) 抄进事件体（D5），重放不读设置存储。
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import http.client
import ipaddress
import json
import re
import threading
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from paoding_adapter.contract import EndpointProxy, KeyRing
from paoding_graph.contract import BadBody, GraphHttp, GraphService, MountError, ReadonlyAllow, canonicalize

KEY_NOTE = "密钥重启后失效，可用环境变量持久注入"  # 裁决附加 2：设置页常显
CAP_KEYS = ("global_usd_milli", "open_usd_milli", "open_wall_s", "practice_usd_milli", "practice_wall_s")
ROLES = ("draft", "bootstrap", "reason", "explore", "verify", "solve")  # solve：开放道的求解会话（租约的 kind）
# 后加的角色：这一项加进来之前写下的快照照旧有效、摘要不变，缺的那一项按 route_of 的规矩取
LATE_ROLES = ("solve",)
TIERS = ("strong", "mid", "light")
PROFILE_INTS = {"context_window": (1_000, 10_000_000), "compact_at": (10, 95)}  # 模型档案里可缺的两个整数项
OPTIONAL_PROFILE = ("format", *PROFILE_INTS)
RISKS = ("r0", "r1", "r2")
SLOT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_SECRETISH = re.compile(r"(api_?key|secret|password|token)$", re.I)


def defaults(*, endpoint: str = "", model: str = "", global_cap_usd_milli: int = 500_000) -> dict[str, Any]:
    """第一次启动时的设置：全局硬顶取今天写死的 500 美元；单题与练习的顶取占位值（与 qicao 的 DEFAULT_CAPS
    同一组数，起草的默认预算与内核硬顶对得上），在设置页改。一个缺省模型档案，六个角色都指它，密钥槽 default。
    端点与模型 id 从 config.yaml 迁入（03 §7）。"""
    return {
        "caps": {
            "global_usd_milli": global_cap_usd_milli,
            "open_usd_milli": min(20_000, global_cap_usd_milli),
            "open_wall_s": 14_400,
            "practice_usd_milli": min(500, global_cap_usd_milli),
            "practice_wall_s": 1_800,
        },
        "risk": [],
        # 运行时扩权（docs/design/runtime-grants/ §12 第四步起缺省开）：一句话开题零出站，执行时按需申请；
        # 练习道白名单就是信封的 allow.net_patterns。旧快照没有这一节时仍按关（grants_of），切换要写一版设置
        "grants": {"runtime": True, "auto": {"practice": True}},
        # 开放道（docs/design/open-lane/ §11 回滚开关）：关掉后一句话开题恢复判据先行，判不了就拒绝；
        # 已开的开放道任务照常可读、可关。旧快照没有这一节时按开（lanes_of）
        "lanes": {"open": True},
        "models": {
            "profiles": [
                {
                    "name": "default",
                    "endpoint": endpoint,
                    "model": model,
                    "family": "",
                    "tier": "strong",
                    "key_slot": "default",
                }
            ],
            "routes": dict.fromkeys(ROLES, "default"),
        },
    }


def digest_of(settings: dict[str, Any]) -> str:
    return hashlib.sha256(canonicalize(settings)).hexdigest()


# ---------- 校验：确定性代码在写入时检查，不靠界面“不给选”（03 §1） ----------


def _pos_int(v: object, where: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise BadBody(f"{where} 取正整数，不是 {v!r}")
    return v


def _no_secrets(obj: object, where: str = "settings") -> None:
    """设置存储里不许出现密钥（03 §4.1 第 2 条）：键名像密钥的一律拒绝。密钥走 /v1/keys。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and _SECRETISH.search(k):
                raise BadBody(f"{where}.{k}：设置里不放密钥，密钥用 PUT /v1/keys/{{slot}} 注入")
            _no_secrets(v, f"{where}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _no_secrets(v, f"{where}[{i}]")


def validate(raw: object) -> dict[str, Any]:
    # grants 节可缺：这一节加进来之前写下的快照照旧有效、摘要不变，缺省即"运行时扩权关"
    allowed = {"caps", "risk", "models", "grants", "budget", "lanes", "net"}
    if not isinstance(raw, dict) or not {"caps", "risk", "models"} <= set(raw) <= allowed:
        raise BadBody("settings 是 {caps, risk, models} 三项，可选 grants、budget、lanes、net")
    _no_secrets(raw)
    caps = raw["caps"]
    if not isinstance(caps, dict) or set(caps) != set(CAP_KEYS):
        raise BadBody(f"caps 是 {list(CAP_KEYS)} 五项")
    c = {k: _pos_int(caps[k], f"caps.{k}") for k in CAP_KEYS}  # 每道顶都必须给：硬顶不可关
    # 三道顶的次序：练习 ≤ 单题 ≤ 全局（03 §5）
    if c["open_usd_milli"] > c["global_usd_milli"]:
        raise BadBody(f"单题硬顶 {c['open_usd_milli']} 超过全局硬顶 {c['global_usd_milli']}（毫美元）")
    if c["practice_usd_milli"] > c["open_usd_milli"]:
        raise BadBody(f"练习上限 {c['practice_usd_milli']} 超过单题硬顶 {c['open_usd_milli']}（毫美元）")
    if c["practice_wall_s"] > c["open_wall_s"]:
        raise BadBody(f"练习墙钟上限 {c['practice_wall_s']} 超过单题墙钟硬顶 {c['open_wall_s']}（秒）")

    risk = raw["risk"]
    if not isinstance(risk, list):
        raise BadBody("risk 是有序规则表")
    rules = []
    for i, r in enumerate(risk):
        if (
            not isinstance(r, dict)
            or set(r) != {"resource", "pattern", "actions", "risk"}
            or not all(isinstance(r[k], str) and r[k] for k in ("resource", "pattern"))
            or not isinstance(r["actions"], list)
            or not all(isinstance(a, str) and a for a in r["actions"])
            or r["risk"] not in RISKS
        ):
            raise BadBody(f"risk[{i}] 是 {{resource, pattern, actions: [..], risk: r0|r1|r2}}")
        rules.append({k: copy.deepcopy(r[k]) for k in ("resource", "pattern", "actions", "risk")})

    models = raw["models"]
    if not isinstance(models, dict) or set(models) != {"profiles", "routes"}:
        raise BadBody("models 是 {profiles, routes}")
    profiles, names = [], set()
    fields = ("name", "endpoint", "model", "family", "tier", "key_slot")
    for i, p in enumerate(models["profiles"] if isinstance(models["profiles"], list) else [None]):
        # format、context_window、compact_at 可缺（加进来之前写下的快照照旧有效、摘要不变）；format 缺省即 anthropic
        keys = set(p) - set(OPTIONAL_PROFILE) if isinstance(p, dict) else set()
        if not isinstance(p, dict) or keys != set(fields) or not all(isinstance(p[k], str) for k in fields):
            raise BadBody(
                f"models.profiles[{i}] 是 {{{', '.join(fields)}}}，都取字符串；可选 {'、'.join(OPTIONAL_PROFILE)}"
            )
        if "format" in p and p["format"] not in FORMATS:
            raise BadBody(f"models.profiles[{i}].format 取 {FORMATS}")
        # 上下文窗口（token）与压缩比例（百分数）：交给会话的 CLI，让它按真窗口压缩（19 YH2；17 §8.2 的那一栏）
        for k, (lo, hi) in PROFILE_INTS.items():
            if k in p and (type(p[k]) is not int or not lo <= p[k] <= hi):
                raise BadBody(f"models.profiles[{i}].{k} 取 {lo} 到 {hi} 的整数")
        if not p["name"] or p["name"] in names:
            raise BadBody(f"models.profiles[{i}].name 须非空且不重名")
        if p["tier"] not in TIERS:
            raise BadBody(f"models.profiles[{i}].tier 取 {TIERS}")
        if not SLOT_RE.fullmatch(p["key_slot"]):
            raise BadBody(f"models.profiles[{i}].key_slot 取小写字母、数字、- 与 _，至多 32 字符")
        names.add(p["name"])
        profiles.append({k: p[k] for k in fields} | {k: p[k] for k in OPTIONAL_PROFILE if k in p})
    if not profiles:
        raise BadBody("models.profiles 至少一个档案")
    routes = models["routes"]
    if not isinstance(routes, dict) or not set(ROLES) - set(LATE_ROLES) <= set(routes) <= set(ROLES):
        raise BadBody(f"models.routes 是 {list(ROLES)} 六个角色（{'、'.join(LATE_ROLES)} 可缺）")
    for role in ROLES:
        if role in routes and routes[role] not in names:
            raise BadBody(f"models.routes.{role}={routes[role]!r} 不是已登记的档案")
    out = {
        "caps": c,
        "risk": rules,
        "models": {"profiles": profiles, "routes": {r: routes[r] for r in ROLES if r in routes}},
    }
    if "grants" in raw:
        g = raw["grants"]
        if (
            not isinstance(g, dict)
            or not {"runtime", "auto"} <= set(g) <= {"runtime", "auto", "readonly_allow", "statement", "spans"}
            or not isinstance(g["runtime"], bool)
            or not isinstance(g.get("statement", True), bool)
            or not isinstance(g.get("spans", True), bool)
            or not isinstance(g["auto"], dict)
            or set(g["auto"]) != {"practice"}
            or not isinstance(g["auto"]["practice"], bool)
        ):
            raise BadBody(
                "grants 是 {runtime: bool, auto: {practice: bool}, readonly_allow?: [...], "
                "statement?: bool, spans?: bool}"
            )
        out["grants"] = {"runtime": g["runtime"], "auto": {"practice": g["auto"]["practice"]}}
        if "statement" in g:
            # 题面里写明的地址开题即批（docs/design/fenjue/17-exec-model.md §7.3，体质修炼 006-7）的回滚开关：
            # 可缺，缺即开；只在做完模型的题上有作用。写 false 即回到开题零出站、地址一律执行时申请
            out["grants"]["statement"] = g["statement"]
        if "spans" in g:
            # 端口段与整台主机（17 §7.3，体质修炼 006-8）的回滚开关：可缺，缺即开；只在做完模型的题上、
            # 本部署接上了任务级环境时有作用。写 false 即回到只收 主机:端口，写了另两种形状的开题拒（not_enabled）
            out["grants"]["spans"] = g["spans"]
        if "readonly_allow" in g:  # 开放道只读白名单（地图 Q36）：可缺，缺即空
            out["grants"]["readonly_allow"] = _readonly_allow(g["readonly_allow"])
    if "lanes" in raw:
        ln = raw["lanes"]
        if (
            not isinstance(ln, dict)
            or not {"open"} <= set(ln) <= {"open", "idle_close_days", "review", "exec_model"}
            or not isinstance(ln["open"], bool)
            or not isinstance(ln.get("review", True), bool)
            or ln.get("exec_model", "shifts") not in EXEC_MODELS
        ):
            raise BadBody(
                "lanes 是 {open: bool, idle_close_days?: 正整数, review?: bool, exec_model?: continuous | shifts}"
            )
        out["lanes"] = {"open": ln["open"]}
        if "idle_close_days" in ln:  # 开放道交付后闲置多久自动关（地图 Q33）；缺省 7 天
            out["lanes"]["idle_close_days"] = _pos_int(ln["idle_close_days"], "lanes.idle_close_days")
        if "review" in ln:  # 开放道交付后起复核会话（地图 Q34，open-lane §12 第 4 条：缺省开，花费在验证份额内）
            out["lanes"]["review"] = ln["review"]
        if "exec_model" in ln:
            # 开放道的执行模型（docs/design/fenjue/17-exec-model.md §3.4，体质修炼 006-1）：continuous 是做到做完为止，
            # shifts 是班次模型（旧行为）。新开的题照它抄入，在跑的题不受影响。可缺：一期的各份没有全部合入之前
            # 缺省仍是 shifts，全部合入的那一份把缺省翻成 continuous
            out["lanes"]["exec_model"] = ln["exec_model"]
    if "net" in raw:
        # 包源表（docs/design/fenjue/17-exec-model.md §7.1、§7.2）：可缺，缺即内置的那一张（packages_of）
        nt = raw["net"]
        if not isinstance(nt, dict) or set(nt) != {"packages"}:
            raise BadBody("net 是 {packages: [主机:端口, …]}")
        out["net"] = {"packages": _packages(nt["packages"])}
    if "budget" in raw:
        # 时限与花费分开的开关（docs/design/external-verdict/ §5.6）：缺省 elapsed 即旧行为
        bd = raw["budget"]
        if not isinstance(bd, dict) or set(bd) != {"wall_mode", "life_s"} or bd["wall_mode"] not in WALL_MODES:
            raise BadBody(f"budget 是 {{wall_mode: {'|'.join(WALL_MODES)}, life_s: 正整数}}")
        out["budget"] = {"wall_mode": bd["wall_mode"], "life_s": _pos_int(bd["life_s"], "budget.life_s")}
    return out


# 包源表（docs/design/fenjue/17-exec-model.md §7.1、§7.2；体质修炼 006-10 的设置层一侧）：出站档位是“包源”的任务，
# 执行环境除了授权范围里的地址，还连得上这张表里的。表是数据：公共包索引与系统包源，可以整张换成内网镜像。
# 设置里没有 net 这一节时用内置的这一张（旧快照照旧有效、摘要不变）；写了就以写的为准，写成空表即一个也不放。
PACKAGE_SOURCES = ("deb.debian.org:80", "deb.debian.org:443", "pypi.org:443", "files.pythonhosted.org:443")
PACKAGES_MAX = 64
# 一行是 主机:端口。主机是一个写明的名字或地址，不带通配；端口必须写明（执行层编规格时同一条，compile.split_address）
_PACKAGE_ROW = re.compile(
    r"^(?P<host>[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)"
    r":(?:6553[0-5]|655[0-2]\d|65[0-4]\d{2}|6[0-4]\d{3}|[1-5]\d{4}|[1-9]\d{0,3})$"
)
# 出口网关一律不放行的（executor 的 egress.HARD、HOST_NAMES）：这台电脑自己、链路本地、组播与保留段。
# 写进表里也连不上，所以在这里就说清楚。宿主在局域网里的地址这里看不出来，由网关启动时现查
NEVER_NETS = tuple(ipaddress.ip_network(n) for n in ("0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "224.0.0.0/3"))
NEVER_NAMES = ("localhost", "host.docker.internal", "gateway.docker.internal")


def _never(host: str) -> bool:
    if host in NEVER_NAMES or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return any(ip in n for n in NEVER_NETS)


def _packages(v: object) -> list[str]:
    if not isinstance(v, list) or len(v) > PACKAGES_MAX:
        raise BadBody(f"net.packages 是至多 {PACKAGES_MAX} 行的列表")
    out: list[str] = []
    for i, row in enumerate(v):
        m = _PACKAGE_ROW.fullmatch(row) if isinstance(row, str) else None
        if m is None:
            raise BadBody(f"net.packages[{i}] 要写成 主机:端口，主机是一个写明的名字或地址、不带通配：{row!r}")
        host = m["host"].lower()
        if _never(host):
            raise BadBody(
                f"net.packages[{i}] 是这台电脑自己或网关一律不放行的地址：{row!r}。内网镜像请写它在内网里的名字或地址"
            )
        row = f"{host}:{row.rpartition(':')[2]}"  # 主机名不分大小写：存小写的，查重也按它
        if row in out:
            raise BadBody(f"net.packages[{i}] 重复：{row}")
        out.append(row)
    return out


def packages_of(settings: dict[str, Any]) -> tuple[str, ...]:
    """此刻生效的包源表：设置里写了就是写的那一张（可以是空的），没写即内置的。"""
    net = settings.get("net")
    return tuple(net["packages"]) if net is not None else PACKAGE_SOURCES


# 只读白名单的一行：net 的 host:port，主机名可用 fnmatch 通配（*、?），端口必须写明
# （与扩权申请同一形状，异议 006 第 1 项）
READONLY_NET = re.compile(r"^[^\s:/\[\]]+:(?:6553[0-5]|655[0-2]\d|65[0-4]\d{2}|6[0-4]\d{3}|[1-5]\d{4}|[1-9]\d{0,3})$")
READONLY_MAX = 200


def _readonly_allow(v: object) -> list[dict[str, str]]:
    if not isinstance(v, list) or len(v) > READONLY_MAX:
        raise BadBody(f"grants.readonly_allow 是至多 {READONLY_MAX} 行的列表")
    out: list[dict[str, str]] = []
    for i, r in enumerate(v):
        if not isinstance(r, dict) or set(r) != {"resource", "pattern"} or r["resource"] != "net":
            raise BadBody(f"grants.readonly_allow[{i}] 是 {{resource: net, pattern: 主机:端口}}")
        if not isinstance(r["pattern"], str) or not READONLY_NET.match(r["pattern"]) or r["pattern"].startswith("*:"):
            raise BadBody(f"grants.readonly_allow[{i}].pattern 要写成 主机:端口，主机名不能整个是 *：{r['pattern']!r}")
        row = {"resource": "net", "pattern": r["pattern"]}
        if row in out:
            raise BadBody(f"grants.readonly_allow[{i}] 重复")
        out.append(row)
    return out


def readonly_of(settings: dict[str, Any], version: int) -> ReadonlyAllow | None:
    """设置里的只读白名单；缺或空即 None（开放道的扩权一事一卡）。摘要只算白名单本身，版本取设置版本。"""
    rows = (settings.get("grants") or {}).get("readonly_allow") or []
    if not rows:
        return None
    return ReadonlyAllow(
        rows=tuple((r["resource"], r["pattern"]) for r in rows),
        version=version,
        digest=hashlib.sha256(canonicalize(rows)).hexdigest(),
    )


WALL_MODES = ("elapsed", "spend")
EXEC_MODELS = ("continuous", "shifts")  # 设置 lanes.exec_model 的取值；内核只认识 continuous，shifts 即不抄入
FORMATS = ("anthropic", "openai")  # 与 adapter 的 proxy.FORMATS 同一份取值
DEFAULT_BUDGET = {"wall_mode": "elapsed", "life_s": 7 * 86400}


def exec_model_of(settings: dict[str, Any]) -> str | None:
    """给内核 Config 的执行模型：设置里写了 continuous 才抄入；缺省与 shifts 都是 None（班次模型）。"""
    return "continuous" if (settings.get("lanes") or {}).get("exec_model") == "continuous" else None


def budget_of(settings: dict[str, Any]) -> dict[str, Any]:
    """设置里的 budget 节；缺省（旧快照）即 wall_mode=elapsed，哮天犬照旧按开题墙钟关题。"""
    return settings.get("budget") or dict(DEFAULT_BUDGET)


def route_of(settings: dict[str, Any], role: str) -> str:
    """角色 → 档案名。solve 可缺（加这一项之前写下的快照）：缺即 default 档案——第一次启动时按启动配置的端点与模型
    建的那一个，通常就是加这一项之前求解会话实际用的；没有 default 档案时跟 reason 走。设置页存一次就写实了。"""
    routes = settings["models"]["routes"]
    if role in routes:
        return str(routes[role])
    if any(p["name"] == "default" for p in settings["models"]["profiles"]):
        return "default"
    return str(routes["reason"])


def grants_of(settings: dict[str, Any]) -> dict[str, Any]:
    """设置里的 grants 节；缺省（旧快照）即运行时扩权关、练习道自动批准开。"""
    return settings.get("grants") or {"runtime": False, "auto": {"practice": True}}


def _changed(old: dict[str, Any], new: dict[str, Any], prefix: str = "") -> list[str]:
    out: list[str] = []
    for k in sorted(set(old) | set(new)):
        a, b, path = old.get(k), new.get(k), f"{prefix}{k}"
        if isinstance(a, dict) and isinstance(b, dict):
            out += _changed(a, b, path + ".")
        elif a != b:
            out.append(path)
    return out


# ---------- 存储 ----------


class SettingsStore:
    def __init__(self, root: Path, initial: dict[str, Any]) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.snap, self.logf = root / "settings.json", root / "settings.log"
        self._lock = threading.Lock()
        if self.snap.exists():
            doc = json.loads(self.snap.read_text(encoding="utf-8"))
            self.version, self.settings = int(doc["version"]), validate(doc["settings"])
        else:
            self.version, self.settings = 1, validate(initial)
            self._write()
            self._append({"version": 1, "from": None, "to": self.digest, "keys": ["*"], "by": "init"})

    @property
    def digest(self) -> str:
        return digest_of(self.settings)

    def doc(self) -> dict[str, Any]:
        return {"version": self.version, "digest": self.digest, "settings": copy.deepcopy(self.settings)}

    def put(self, base_digest: str, raw: object, by: str) -> dict[str, Any]:
        new = validate(raw)
        with self._lock:
            if base_digest != self.digest:
                raise MountError(409, "stale_view", "设置在你读过之后被改过：重读再改", current=self.digest)
            keys = _changed(self.settings, new)
            if not keys:
                return self.doc()
            old = self.digest
            self.version, self.settings = self.version + 1, new
            self._write()
            self._append({"version": self.version, "from": old, "to": self.digest, "keys": keys, "by": by})
            return self.doc()

    def log(self) -> list[dict[str, Any]]:
        if not self.logf.exists():
            return []
        return [json.loads(line) for line in self.logf.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _write(self) -> None:
        tmp = self.snap.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": self.version, "settings": self.settings}, ensure_ascii=False, indent=1))
        tmp.replace(self.snap)

    def _append(self, rec: dict[str, Any]) -> None:
        with self.logf.open("a", encoding="utf-8") as f:
            f.write(json.dumps({**rec, "ts": int(time.time() * 1000)}, ensure_ascii=False) + "\n")

    # ---------- 读的钩子（起草模型等，03 §3.4） ----------

    def profile(self, name: str) -> dict[str, Any] | None:
        return next((dict(p) for p in self.settings["models"]["profiles"] if p["name"] == name), None)

    def resolve(self, role: str, override: str | None = None) -> dict[str, Any]:
        """角色 → 模型档案（端点、模型 id、密钥槽）。override 是任务级覆盖：只能选已登记档案，不能填端点或密钥。"""
        if role not in ROLES:
            raise KeyError(f"没有角色 {role!r}")
        name = override or route_of(self.settings, role)
        p = self.profile(name)
        if p is None:
            raise KeyError(f"没有模型档案 {name!r}：任务级只能从已登记档案里选")
        return p


# ---------- 测试连接（前端重新设计 v5 第二期：模型要测通才能存） ----------

PROBE_TIMEOUT_S = 20
_PROBE_WHY = {
    401: ("bad_key", "密钥无效（上游回 401）"),
    403: ("bad_key", "密钥没有权限（上游回 403）"),
    404: ("not_found", "接口地址或模型 ID 不对（上游回 404）"),
    429: ("rate_limited", "上游限流了（429），稍后再测"),
}


def probe(profile: dict[str, Any], keyring: KeyRing, default_upstream: str, tls: Any = None) -> dict[str, Any]:
    """按档案实际调一次上游，看连不连得通：format=anthropic（缺省）调 /v1/messages（x-api-key），
    format=openai 调 {endpoint}/chat/completions（Bearer）；都只要 1 个 token。

    只读档案的 endpoint、model、key_slot、format 四项，可以是还没保存的档案。密钥只从钥匙环取，不经请求体；
    回给页面的说明一律先去掉密钥。这一次调用不经端点代理，不记花费（至多几个 token）。"""
    endpoint = str(profile.get("endpoint") or "") or default_upstream
    model = str(profile.get("model") or "")
    slot = str(profile.get("key_slot") or "")
    fmt = str(profile.get("format") or "anthropic")
    if fmt not in FORMATS:
        return {"ok": False, "code": "bad_format", "message": f"格式取 {' 或 '.join(FORMATS)}"}
    if fmt == "openai" and not profile.get("endpoint"):
        return {
            "ok": False,
            "code": "bad_endpoint",
            "message": "OpenAI 格式要写接口地址（例如 https://…/v1），缺省上游是 Anthropic 格式",
        }
    if not model:
        return {
            "ok": False,
            "code": "no_model",
            "message": "没写模型 ID：填上再测（不写时用命令行的缺省模型，没法单独测）",
        }
    if not SLOT_RE.fullmatch(slot):
        return {"ok": False, "code": "bad_slot", "message": "密钥槽名不对"}
    key = keyring.get(slot)
    if not key:
        return {"ok": False, "code": "key_not_set", "message": f"密钥槽 {slot} 还没有密钥：先填密钥再测"}
    up = urllib.parse.urlsplit(endpoint)
    if up.scheme not in ("http", "https") or not up.netloc:
        return {"ok": False, "code": "bad_endpoint", "message": "接口地址要以 http:// 或 https:// 开头"}
    conn: http.client.HTTPConnection
    if up.scheme == "https":
        conn = http.client.HTTPSConnection(up.netloc, timeout=PROBE_TIMEOUT_S, context=tls)
    else:
        conn = http.client.HTTPConnection(up.netloc, timeout=PROBE_TIMEOUT_S)
    body = json.dumps({"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "ping"}]})
    if fmt == "openai":
        headers = {"content-type": "application/json", "authorization": f"Bearer {key}"}
        route = up.path.rstrip("/") + "/chat/completions"
    else:
        headers = {"content-type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"}
        route = up.path.rstrip("/") + "/v1/messages"
    t0 = time.monotonic()
    try:
        conn.request("POST", route, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(4096)
    except OSError as e:
        return {
            "ok": False,
            "code": "unreachable",
            "message": keyring.redact(f"连不上 {up.netloc}：{type(e).__name__}: {e}"),
        }
    finally:
        conn.close()
    ms = round((time.monotonic() - t0) * 1000)
    if 200 <= resp.status < 300:
        return {"ok": True, "latency_ms": ms, "status": resp.status}
    code, msg = _PROBE_WHY.get(resp.status, ("upstream_error", f"上游回 {resp.status}"))
    detail = raw.decode("utf-8", "replace")[:300]
    try:
        err = json.loads(detail).get("error")
        detail = str(err.get("message") if isinstance(err, dict) else err or "")
    except (ValueError, AttributeError):
        pass
    return {
        "ok": False,
        "latency_ms": ms,
        "status": resp.status,
        "code": code,
        "message": keyring.redact(f"{msg}：{detail}" if detail else msg),
    }


# ---------- 接进全栈 ----------


class SettingsHub:
    """设置存储 + 钥匙环的端点；每次设置变更推到图服务（单题硬顶、设置摘要）与端点代理（全局硬顶）。"""

    def __init__(
        self, store: SettingsStore, graph: GraphService, proxy: EndpointProxy, *, spans_live: bool = False
    ) -> None:
        """spans_live：本部署接上了任务级环境（出口网关执行得了端口段与整台主机）。没接上时设置项 grants.spans
        怎么写，内核的形状开关都关着。"""
        self.store, self.graph, self.proxy = store, graph, proxy
        self.spans_live = spans_live
        self.keyring: KeyRing = proxy.keyring
        # 设置变更后要跟着换的别处（一句话开题：内核的练习道信封抄设置层的练习上限）
        self.listeners: list[Callable[[dict[str, Any]], None]] = []
        self.apply()

    def apply(self) -> None:
        caps = self.store.settings["caps"]
        self.graph.cfg = dataclasses.replace(
            self.graph.cfg,
            open_cap_usd_milli=caps["open_usd_milli"],
            open_cap_wall_s=caps["open_wall_s"],
            settings=(self.store.version, self.store.digest),
            grants_runtime=grants_of(self.store.settings)["runtime"],
            grants_auto_practice=grants_of(self.store.settings)["auto"]["practice"],
            risk_table=tuple(dict(r) for r in self.store.settings["risk"]),
            wall_mode=budget_of(self.store.settings)["wall_mode"],
            life_s=budget_of(self.store.settings)["life_s"],
            model_profiles=frozenset(p["name"] for p in self.store.settings["models"]["profiles"]),
            readonly_allow=readonly_of(self.store.settings, self.store.version),
            idle_close_s=int((self.store.settings.get("lanes") or {}).get("idle_close_days", 7)) * 86400,
            review_open=bool((self.store.settings.get("lanes") or {}).get("review", True)),
            exec_model=exec_model_of(self.store.settings),
            scope_spans=self.spans_live and bool(grants_of(self.store.settings).get("spans", True)),
        )
        self.proxy.cfg.global_cap_usd_milli = caps["global_usd_milli"]
        for fn in self.listeners:
            fn(self.store.settings)

    def mount(self, http: GraphHttp) -> None:
        http.mount("GET", r"/v1/settings", lambda q, b: self.store.doc())
        http.mount("PUT", r"/v1/settings", self._put, human=True)
        http.mount("GET", r"/v1/settings/log", lambda q, b: {"items": self.store.log()})
        http.mount("GET", r"/v1/keys", lambda q, b: self.keys(), human=True)
        http.mount("PUT", r"/v1/keys/(?P<slot>[^/]+)", self._key_put, human=True)
        http.mount("DELETE", r"/v1/keys/(?P<slot>[^/]+)", self._key_clear, human=True)
        http.mount("DELETE", r"/v1/keys", self._keys_clear, human=True)
        http.mount("POST", r"/v1/models/test", self._probe, human=True)

    def _probe(self, q: dict[str, str], body: dict[str, Any] | None) -> dict[str, Any]:
        prof = body.get("profile") if isinstance(body, dict) else None
        if not isinstance(prof, dict):
            raise BadBody("请求体是 {profile: {endpoint, model, key_slot, format?}}")
        _no_secrets(prof, "profile")
        return probe(prof, self.keyring, self.proxy.cfg.upstream, self.proxy.tls)

    def _put(self, q: dict[str, str], body: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(body, dict) or not isinstance(body.get("base_digest"), str) or "settings" not in body:
            raise BadBody("请求体是 {base_digest, settings}")
        out = self.store.put(body["base_digest"], body["settings"], by="human")
        self.apply()
        return out

    def keys(self) -> dict[str, Any]:
        slots = {p["key_slot"] for p in self.store.settings["models"]["profiles"]}
        known = {s["slot"] for s in self.keyring.status()}
        extra = [self.keyring.slot_status(s) for s in sorted(slots - known)]
        return {"slots": sorted(self.keyring.status() + extra, key=lambda s: s["slot"]), "note": KEY_NOTE}

    def _slot(self, q: dict[str, str]) -> str:
        slot = q.get("slot", "")
        if not SLOT_RE.fullmatch(slot):
            raise BadBody("槽名取小写字母、数字、- 与 _，至多 32 字符")
        return slot

    def _key_put(self, q: dict[str, str], body: dict[str, Any] | None) -> dict[str, Any]:
        slot = self._slot(q)
        key = body.get("key") if isinstance(body, dict) else None
        if not isinstance(key, str):
            raise BadBody("请求体是 {key}")
        try:
            st = self.keyring.set(slot, key, source="page")
        except ValueError as e:  # 消息里不带密钥
            raise BadBody(str(e)) from None
        return {**st, "note": KEY_NOTE}

    def _key_clear(self, q: dict[str, str], body: dict[str, Any] | None) -> dict[str, Any]:
        slot = self._slot(q)
        self.keyring.clear(slot)
        return {**self.keyring.slot_status(slot), "note": KEY_NOTE}

    def _keys_clear(self, q: dict[str, str], body: dict[str, Any] | None) -> dict[str, Any]:
        self.keyring.clear_all()
        return self.keys()
