"""题面里写明的地址（体质修炼 006-7；docs/design/fenjue/17-exec-model.md §7.3）。确定性，不调模型。

从抽取结果与草案得出一张表：原文里字面出现的每个地址，在题面的哪一段、第几句、默认进不进授权范围。
表里的值都逐字取自原文；模型只能指认区间表里已有的区间，写不出一个原文里没有的地址。

每个地址都上表，人在新建页看得到全部、可以勾上或去掉。默认进不进（aside 一栏，空即默认进）：
- 区间表里的地址与网址，默认进；落在引用材料里的默认不进。认引用材料有两道，哪一道认了都算：起草把这个
  区间指认为 quoted（起草可用时）；地址落在引号里或引用行里（机械的，起草可用不可用都查）。所以起草不可用、
  按原话直开时得到的表，与起草可用而没有标任何引用时的相同。起草指认为参考资料的、没有指认的地址照样默认进：
  人写在题面里的地址就是人批的，模型的指认只用来多认出引用材料，不用来放行。
- 代码里的地址。抽取时整段代码是一个区间，里面的地址不单列，这里再认一遍。行内代码里只有这一个地址的，
  反引号只是排版；行内代码是一条连这个地址的命令的（`curl http://q1.lab:8810/start`），是人写给智能体去跑的。
  这两种当普通地址：照样过上面两道（起草可以把这个代码区间指认为 quoted；它在引号里或引用行里算 quote，
  判“引号里只有它”时连反引号一起看）。代码块里的、与别的内容写在同一段行内代码里的，算引用材料（code）。
- 那台电脑上的地址（回环）上表但不能进（blocked）：它不是 `net` 资源，要等宿主回环的通路。

引用材料里的默认不进：日志、报错、别人发来的文字里出现的地址，不是人写给智能体去访问的。人勾上的才进，
规则的来源里带 picked。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .draft import Draft
from .extract import Extraction, addresses

LOOPBACK_NAMES = ("localhost", "host.docker.internal", "gateway.docker.internal")
# 一对引号里的一段（不跨行）。直引号成对出现时才算
_QUOTED = re.compile(r"“([^”\n]*)”|「([^」\n]*)」|『([^』\n]*)』|\"([^\"\n]*)\"")
# 行内代码是一条连地址的命令：开头（可带 $ 提示符）是这几个连接用的命令之一（评测基建第二件，2026-12-06）
_CONNECT = re.compile(
    r"\s*(?:\$\s*)?(?:curl|wget|https?|xh|websocat|socat|grpcurl|openssl\s+s_client)\s", re.IGNORECASE
)


class BadPick(ValueError):
    """人的勾选对不上那张表：地址不在题面里、勾了进不了的地址。起草服务回 400。"""


@dataclass(frozen=True)
class Stated:
    value: str  # 主机:端口，逐字取自原文（网址取它的主机与端口）
    start: int  # 题面里的码位区间 [start, end)
    end: int
    sentence: int  # 第几句，从 1 起
    span: str  # 区间表里的 id：地址或网址区间；代码里再认出来的是它所在的代码区间
    aside: str = ""  # 默认不进的原因：quoted 起草标的引用材料；quote 引号或引用行里；code 代码里
    blocked: str = ""  # 进不了授权范围的原因（loopback）；空即可以

    def row(self, on: bool) -> dict[str, Any]:
        return {**self.__dict__, "on": on}

    def default(self) -> bool:
        """人没有表态时进不进：引用材料里的不进，进不了的不进，其余进。"""
        return not self.aside and not self.blocked

    def origin(self) -> dict[str, Any]:
        """规则的来源字段 from（内核只存不解释）。默认不进、人勾上才进来的带 picked。"""
        out: dict[str, Any] = {"start": self.start, "end": self.end, "sentence": self.sentence}
        return {**out, "picked": True} if self.aside else out


def loopback(host: str) -> bool:
    h = host.lower().rstrip(".")
    return h in LOOPBACK_NAMES or h == "0.0.0.0" or bool(re.fullmatch(r"127(?:\.\d{1,3}){3}", h))


def sentence_no(ext: Extraction, pos: int) -> int:
    """pos 落在第几句（从 1 起）。句子按抽取的切法；落在两句之间的归前一句。"""
    n = 1
    for i, sp in enumerate(ext.of("sentence"), 1):
        if sp.start <= pos:
            n = i
    return n


def in_quote(text: str, a: int, b: int) -> bool:
    """[a, b) 是不是落在引用的文字里：所在的行是引用行（以 > 开头），或者它在一对引号里、引号里还有别的内容。
    引号里只有这一个地址的不算：那是在强调它，不是在引用别人的话。"""
    lo = text.rfind("\n", 0, a) + 1
    hi = text.find("\n", b)
    line = text[lo : len(text) if hi < 0 else hi]
    if line.lstrip().startswith(">"):
        return True
    for m in _QUOTED.finditer(line):
        g = next(i for i in range(1, 5) if m.group(i) is not None)
        if lo + m.start(g) <= a and b <= lo + m.end(g) and m.group(g).strip() != text[a:b]:
            return True
    return False


def candidates(ext: Extraction, d: Draft | None, url_ports: dict[str, int] | None = None) -> list[Stated]:
    """d：草案；没有（回车之前的前置抽取、按原话直开）时只有机械的那一道。
    同一个地址在原文里出现几次只上表一次：有默认进的那一次就取它，否则取最先的一次。"""
    roles = dict(d.entries) if d is not None else {}
    found: list[Stated] = []
    for sp in ext.of("addr") + ext.of("url"):
        aside = "quoted" if roles.get(sp.id) == "quoted" else "quote" if in_quote(ext.text, sp.start, sp.end) else ""
        found.append(Stated(str(sp.value), sp.start, sp.end, sentence_no(ext, sp.start), sp.id, aside))
    for sp in ext.of("code"):
        fenced = sp.text.startswith("```")
        command = not fenced and bool(_CONNECT.match(str(sp.value)))
        for a, b, value in addresses(sp.text, url_ports):
            alone = not fenced and sp.text[a:b] == str(sp.value).strip()
            aside = "code"
            if alone or command:  # 与正文里的地址过同样两道，引号与引用行按整段行内代码（连反引号）看
                aside = (
                    "quoted"
                    if roles.get(sp.id) == "quoted"
                    else "quote"
                    if in_quote(ext.text, sp.start, sp.end)
                    else ""
                )
            start = sp.start + a
            found.append(Stated(value, start, sp.start + b, sentence_no(ext, start), sp.id, aside))
    best: dict[str, Stated] = {}
    for c in sorted(found, key=lambda c: (bool(c.aside), c.start)):
        best.setdefault(c.value.lower(), c)
    out = sorted(best.values(), key=lambda c: c.start)
    return [Stated(**{**c.__dict__, "blocked": "loopback"}) if loopback(c.value.rpartition(":")[0]) else c for c in out]
