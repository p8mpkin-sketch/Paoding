"""起草服务（设计 §6 service.py、§7）：网页 /new 的后端。不持有令牌，不写图服务，不写保密库。

    POST /v1/drafts/extract {text}                                  → 前置抽取（确定性，不调模型）
    POST /v1/drafts {text, answer?, profile?, draft?, model?, nonce?, overrides?, acceptance?, strict?, stated?}
                                                                    → 校验结果 + 待提交的批次

开题仍由前端用人的令牌提交（禁令三）：先 PUT /v1/blobs 存题面等材料（本机核对哈希），有答案时 PUT /v1/vault
换回 VaultRef 替换批次里的 "$answer"，最后 POST /v1/problems。这里只算，不落任何东西。

- profile：这次起草用哪个已登记的模型档案（确认卡的“起草用”）；缺省取设置里角色路由的“起草”。
- acceptance：人选“人工验收”后给的清单（每项原文区间或人写的陈述），任务改为 accept=human。
- strict：人选了“严格判定”。没有答案、命令或已登记平台就拒绝；缺省（false）判不了的进开放道（open-lane §3.1），
  lane=open 不出确认卡，前端拿到批次直接提交。
- stated：新建页“开题后直接可以访问”那一行的勾选，{地址: 进不进}（体质修炼 006-7）。结果里的 stated 是那张表：
  题面里字面出现的每个地址、在哪一段第几句、进没进（on）、默认不进的原因（aside）、进不了的原因（blocked）。
  只在题面地址开题即批生效的题上有（做完模型、开放道、设置 grants.statement 没关）。
  /v1/drafts/extract 在这项功能生效的部署上也带这张表（只有机械的那一道），新建页回车之前就能列出、勾选。
  这道题不走开题即批时（有判据、人工验收）勾选不作数，结果里没有这张表：勾选是回车之前做的。
- 交回 draft 即不调模型：确认卡改风险或预算（overrides）后重新校验走这条路，模型只在第一次回车时调一次。
- 零确认在第二期一律关（cz 2026-11-19 裁决 #83 第 2 条附条件；内核信封随第三期）：lane 只有 confirm 与 refuse，
  练习道候选照样标 eligible，卡上写"零确认未放行"。
- 答案：人填在答案栏的不回传；从原文答案行剪出的回传一次（secret），前端只拿它写保密库，不存本机。
- 偏移：区间的 start/end 换成 UTF-16 下标，前端字符串直接切；stated 那张表里的同样。批次里规则的来源 from
  是落进事件日志的，用码位（与题面文本的编码无关）。
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from typing import Any

from .catalog import Catalog, Form
from .draft import DraftError, ModelPort, draft_doc, first_json, parse_draft, prompt, system
from .extract import Extraction
from .importer import ImportError_, import_vetted
from .ops import batch, blobs
from .policy import Intake, PriorSource, Settings
from .stated import BadPick, candidates
from .vet import ANSWER_SLOT, Vetted, override, vet

MAX_TEXT = 64 * 1024  # 原文上限（字节）
Drafter = Callable[[Extraction, bool], Any]  # (抽取结果, 有没有答案) → 草案的 JSON 形态
# 档案名（None 即设置里角色路由的“起草”）→ (起草器或 None, 档案名, 没有起草器的原因)；未登记的档案名抛 ValueError
Picker = Callable[[str | None], tuple[Drafter | None, str, str]]


class BadRequest(ValueError):
    pass


def model_drafter(
    model: ModelPort, max_tokens: int = 1200, catalog: Catalog | None = None, quoted: Callable[[], bool] | None = None
) -> Drafter:
    """catalog：判据形态目录（注册表驱动）；有外部平台登记时提示里多一种 external。
    quoted：每次起草时问一次，要不要让模型把引用材料里的地址另标出来（体质修炼 006-7；组装根给的是
    “当前设置下题面地址开题即批生不生效”）。缺省不要，提示与以前逐字相同。"""
    kinds = catalog.kinds() if catalog else None

    def run(ext: Extraction, has: bool) -> Any:
        sys_prompt = system(kinds, bool(quoted and quoted()))
        return first_json(model.complete(sys_prompt, prompt(ext, has), max_tokens))

    return run


def heuristic_drafter(ext: Extraction, has_answer: bool) -> dict[str, Any]:
    """没有模型时的演示起草（假 CLI 后端与端到端测试用）：确定性地挑区间，同样要过 vet。
    目标句取第一个句子；地址都当入口；有答案按答案，否则原文有代码块按命令，否则判不了。"""
    sents = ext.of("sentence")
    first = sents[0] if sents else None
    code = ext.of("code")
    files = ext.of("file")
    form = "answer" if has_answer else ("command" if code else "none")
    base = (first.text if first else ext.text).strip()
    title = base.splitlines()[0][:24] if base else ""
    return {
        "title": title.rstrip("，。,. ") or "无题",
        "goal_sentence": [first.id] if first else [],
        "entries": [{"span": s.id, "role": "entry"} for s in ext.of("addr") + ext.of("url")],
        "deliverable": {"span": files[0].id} if files and has_answer else None,
        "check": {"form": form, **({"spans": [code[0].id]} if form == "command" else {})},
        "deadline": ext.of("duration")[0].id if ext.of("duration") else None,
        "spend": ext.of("money")[0].id if ext.of("money") else None,
        "tier_guess": None,
        "materials": [],
    }


def _u16(text: str) -> Callable[[int], int]:
    acc = [0]
    for ch in text:
        acc.append(acc[-1] + (2 if ord(ch) > 0xFFFF else 1))
    return lambda i: acc[i]


def _spans(ext: Extraction) -> list[dict[str, Any]]:
    u = _u16(ext.text)
    return [{"id": s.id, "kind": s.kind, "start": u(s.start), "end": u(s.end), "text": s.text} for s in ext.spans]


def _stated(ext: Extraction, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    u = _u16(ext.text)
    return [{**r, "start": u(r["start"]), "end": u(r["end"])} for r in rows]


def _text(body: Any) -> str:
    if not isinstance(body, dict):
        raise BadRequest("请求体须是 JSON 对象")
    t = body.get("text")
    if not isinstance(t, str):
        raise BadRequest("text 须是字符串")
    if len(t.encode()) > MAX_TEXT:
        raise BadRequest(f"原文不超过 {MAX_TEXT} 字节")
    return t


class KaitiService:
    def __init__(
        self,
        intake: Intake,
        settings: Callable[[], Settings],
        priors: PriorSource,
        drafter: Drafter | None,
        profile: str = "",
        catalog: Catalog | None = None,
        pick: Picker | None = None,
    ) -> None:
        """settings 是取设置快照的函数：生命周期地图的设置存储（/v1/settings）上线后由组装根换成它。
        catalog 是判据形态目录（注册表与连接器档案驱动，见 catalog.py）；缺省只有 answer 与 command。
        pick 按档案名逐次给出起草器（宪章 Q28：档案、端点、密钥槽都在设置页，密钥在钥匙环）；
        给了它，drafter 与 profile 就不再用。"""
        self.intake, self.settings, self.priors, self.drafter, self.profile = intake, settings, priors, drafter, profile
        self.catalog = catalog
        self.pick = pick

    def _extract(self, text: str) -> Extraction:
        return self.intake.extract(text)

    def extract_view(self, body: Any) -> dict[str, Any]:
        ext = self._extract(_text(body))
        out = {"text": ext.text, "spans": _spans(ext), "answers": len([a for a in ext.answers if a])}
        if self.settings().stated_ok("open"):
            # 新建页输入框下方那一行（体质修炼 006-7）：回车之前就列出，这道题按开放道去做时这些地址开题后直接可以访问。
            # 这里只有机械的那一道；回车之后起草还可能多认出引用材料，人在这一行表过态的照人的
            rows = [c.row(c.default()) for c in candidates(ext, None, self.intake.url_ports)]
            out["stated"] = _stated(ext, rows)
        return out

    def draft_view(self, body: Any) -> dict[str, Any]:
        text = _text(body)
        answer = body.get("answer")
        if answer is not None and not isinstance(answer, str):
            raise BadRequest("answer 须是字符串")
        nonce = body.get("nonce") or secrets.token_hex(8)
        if not isinstance(nonce, str) or len(nonce) > 64:
            raise BadRequest("nonce 须是不超过 64 字的字符串")
        ext = self._extract(text)
        has = bool((answer or "").strip()) or any(ext.answers)
        want = body.get("profile")
        if want is not None and (not isinstance(want, str) or not 0 < len(want) <= 64):
            raise BadRequest("profile 须是已登记的模型档案名")
        settings = self.settings()
        doc, err, model = body.get("draft"), "", self.profile
        raw = body.get("raw", False)
        if not isinstance(raw, bool) or (raw and doc is not None):
            raise BadRequest("raw 须是 true 或 false，且不能与 draft 同给")
        if raw:
            # 上一轮起草不可用、已按原话开题（地图 Q38）：交回人选的执行模型、预算或知识选项时不再调起草模型，
            # 否则这一轮可能起草成功、换成另一份题面
            err, model = "上一轮起草不可用，这一轮不再调起草模型", ""
        elif doc is not None:
            model = str(body.get("model") or "")[:64]
        else:
            drafter = self.drafter
            if self.pick is not None:
                try:
                    drafter, model, err = self.pick(want)
                except ValueError as e:
                    raise BadRequest(str(e)) from None
            elif want is not None:
                raise BadRequest("本部署的起草不按档案选模型")
            if drafter is None:
                err = err or "本部署没有配置起草模型"
            else:
                try:
                    doc = drafter(ext, has)
                except (DraftError, OSError, ValueError) as e:
                    err = str(e)
        d = None
        if doc is not None:
            try:
                d = parse_draft(doc, ext, model)
            except DraftError as e:
                err = str(e)
        acc = body.get("acceptance")
        if acc is not None and (
            not isinstance(acc, list)
            or not all(isinstance(a, dict) and set(a) <= {"span", "text", "needs"} for a in acc)
        ):
            raise BadRequest("acceptance 须是 [{span} | {text}, needs?] 的列表")
        strict = body.get("strict", False)
        if not isinstance(strict, bool):
            raise BadRequest("strict 须是 true 或 false")
        picks = body.get("stated")
        if picks is not None and (
            not isinstance(picks, dict)
            or not all(isinstance(k, str) and 0 < len(k) <= 300 and isinstance(x, bool) for k, x in picks.items())
        ):
            raise BadRequest("stated 须是 {地址: true | false}")
        try:
            v = vet(
                ext,
                answer,
                d,
                self.intake,
                settings,
                self.priors,
                zero_confirm=False,
                nonce=nonce,
                draft_error=err,
                catalog=self.catalog,
                acceptance=acc or None,
                strict=strict,
                stated=picks or None,
            )
        except BadPick as e:  # 勾选对不上表（地址不在题面里、勾了进不了的地址）
            raise BadRequest(str(e)) from None
        ov = body.get("overrides")
        if ov:
            if not isinstance(ov, dict):
                raise BadRequest("overrides 须是对象")
            try:
                v = override(v, ov, settings)
            except (ValueError, TypeError) as e:
                raise BadRequest(str(e)) from None
        if want is not None and model == want:
            # 人在确认卡上选的起草档案：出处记“人”（重新校验时前端带回同一个 profile；演示起草不按档案，不记）
            for r in v.derivation:
                if r["field"] == "draft.model":
                    r["source"], r["note"] = "human", "你选的起草档案"
        return self._view(v, ext, d, model, nonce, answer)

    def _view(self, v: Vetted, ext: Extraction, d: Any, model: str, nonce: str, answer: str | None) -> dict[str, Any]:
        out: dict[str, Any] = {
            **v.public(),
            "pid": v.pid,
            "nonce": nonce,
            "text": ext.text,
            "spans": _spans(ext),
            "has_answer": v.secret is not None,
            "draft": draft_doc(d) if d is not None else None,
            "model": model,
            "zero_confirm": False,
            "caps": {k: int(self.settings().caps[k]) for k in ("open_usd_milli", "open_wall_s")},
            "blobs": [],
            "ops": None,
        }
        if v.stated:
            out["stated"] = _stated(ext, v.stated)
        if v.lane == "refuse" or v.input is None:
            # 降级路（§5.8）：补判定终点、人工验收（D3）、高级模式、去设置页登记这个平台；
            # 开放道开着时，因“判不了”被拒的题多一条路：不要严格判定，按开放道去做
            out["ways"] = ["endpoint", "human", "advanced", "register_platform"]
            if self.settings().lanes_open and any(n.code == "no_criterion" for n in v.notes):
                out["ways"].insert(0, "open")
            return out
        if v.external is not None or v.needs_ack:
            # 外部判定：创建时才领题，批次由导入生成；命令有外发形状：人勾选之前不给批次
            return out
        return self._ops(out, v, answer)

    def _ops(self, out: dict[str, Any], v: Vetted, answer: str | None) -> dict[str, Any]:
        for name, (media, data) in blobs(v).items():
            out["blobs"].append(
                {
                    "name": name,
                    "media_type": media,
                    "text": data.decode(),
                    "hash": hashlib.sha256(data).hexdigest(),
                    "size": len(data),
                }
            )
        out["ops"] = batch(v, lambda b: hashlib.sha256(b).hexdigest(), ANSWER_SLOT if v.secret is not None else None)
        if v.secret is not None and not (answer or "").strip():
            out["secret"] = v.secret  # 只在答案来自原文答案行时回传：前端拿它写保密库
        return out

    def import_view(
        self,
        form: Form,
        item: dict[str, Any],
        statement: str,
        notice: bytes,
        *,
        now_ms: int,
        nonce: str = "",
        budget: Any = None,
    ) -> dict[str, Any]:
        """从平台导入（§5.8）：领题由调用方做完（组装根），这里排版成与 draft_view 同形的确认卡与批次。"""
        if budget is not None and not isinstance(budget, dict):
            raise BadRequest("budget 须是 {usd_milli?, wall_s?}")
        settings = self.settings()
        nonce = nonce or secrets.token_hex(8)
        try:
            v = import_vetted(
                form,
                item,
                statement,
                notice,
                self.intake,
                settings,
                self.priors,
                now_ms=now_ms,
                nonce=nonce,
                budget=budget,
            )
        except ImportError_ as e:
            raise BadRequest(str(e)) from None
        out: dict[str, Any] = {
            **v.public(),
            "pid": v.pid,
            "nonce": nonce,
            "text": statement,
            "spans": [],
            "has_answer": False,
            "draft": None,
            "model": "",
            "zero_confirm": False,
            "caps": {k: int(settings.caps[k]) for k in ("open_usd_milli", "open_wall_s")},
            "blobs": [],
            "ops": None,
        }
        return self._ops(out, v, None)
