# qicao/：起草（一句话开题）

设计：[`docs/design/kaiti/README.md`](../docs/design/kaiti/README.md)（cz 2026-11-19 裁决：九条全部采纳）。本组件是迁移表第一期。

## 三层里的位置

| 层 | 模块 | 确定性 |
| --- | --- | --- |
| ① 前置抽取 | `extract.py`：答案标签行剪出（`答案：X`、`答案是X`、`Answer: X`）；地址、网址、域名（纯展示，不给起草模型）、时长、金额（`$N`、`N美元`、`N元` 按 intake.yaml 换算）、代码块、文件名、句子 → 区间表；形态用例见 `tests/test_extract_forms.py` | 是 |
| ② 起草 | `draft.py`：模型只指认区间，严格 Schema；经端点代理（`MessagesClient` 拿"开题"账户的任务令牌，不拿密钥） | 否 |
| ③ 校验 | `vet.py`：出处账、答案外泄、判据映射、风险表、预算先验与裁剪、分道 | 是（纯函数） |
| 批次 | `ops.py`：Vetted → 登记 + `open_problem`（`origin.draft = {record: 出处账, lane}`）；答案先进保密库（`vaultio.py`），批次里只有 VaultRef | 是 |
| 服务 | `service.py`（第二期）：`POST /v1/drafts/extract` 与 `POST /v1/drafts` 的实现；`override()`（`vet.py`）收确认卡上人改的风险与预算 | 起草之外是 |

写入路径上没有本组件：开题仍由人的令牌提交（`pd kaiti`，二期网页同一条 `app/submit.ts`）。图服务不调用本组件。

## 数据（`kaiti.d/`，领域词只许写在这里）

- `intake.yaml`：答案标签、URL 缺省端口、模板缺省、零确认开关 `zero_confirm`（**缺省 false**：放行由人按离线读数决定）。
- `practice.yaml`：练习道信封的资源、地址白名单与判官；金额与时长上限取设置层 `caps.practice_*`。
- `priors.placeholder.yaml`：预算先验的占位表。真实的"档位 → 默认预算"表由测试方注入（`--priors`），本仓库不读取任何题库或校准目录。

## 接口

- `PriorSource`：`lookup(tier, signature) → Prior | None`、`version()`；`TablePriors` 是注入表的实现。
- `Settings.from_doc`：读 `/v1/settings` 的形状（生命周期地图 PR #84）：`caps`、`risk`（顺序匹配，未命中 r2）、`models`（起草档案取 `routes.draft`，可按档案名覆盖，不许填端点或密钥）。
- `Settings.grants_runtime`：读设置快照的 `grants.runtime`（运行时扩权，`docs/design/runtime-grants/` §3.1、§12 第四步），没有 `grants` 节即关。开着时 `vet` 的授权恒为工作区一条（`workspace r0`，零出站），起草模型标的入口与参考地址只进 `Vetted.mentions`（`{value, span}`）与 `scope.mention` 出处行（注"执行时如需访问，会按需申请"），不生成规则、不查风险表、不影响道别；`overrides.risk` 无行可改。关着时走旧分支（入口地址即授权），保留作回退与对照臂。
- 题面里写明的地址开题即批（体质修炼 006-7，`docs/design/fenjue/17-exec-model.md` §7.3；`stated.py`）。只在 `Settings.stated_ok(accept)` 为真的题上生效：运行时扩权开着、`lanes.exec_model = continuous`（做完模型）、这道题会进开放道、`grants.statement` 没有关（设置里没写这一项即开，它是回滚开关）。生效时：
  - `vet` 得出一张表 `Vetted.stated`（`public()` 里同名）：原文里字面出现的每个地址一行，`{value, start, end, sentence, span, aside, blocked, on}`。`value` 是 `主机:端口`，逐字取自原文（网址取主机与端口）；`start`、`end` 是题面里的码位区间，`sentence` 是第几句（从 1 起）；`span` 是区间表里的 id（代码里的地址给它所在的代码区间）。
  - 默认都进授权范围（`on: true`），两类除外。引用材料里的默认不进，`aside` 写原因：`quoted` 是起草把这个区间指认为引用材料，`quote` 是地址落在引号里或引用行里（机械的，起草可用不可用都查），`code` 是代码块里的、或与别的内容写在同一段行内代码里的。那台电脑上的地址（回环）上表但不能进，`blocked: "loopback"`：它不是 `net` 资源，等宿主回环的通路。行内代码里只有这一个地址的、行内代码是一条连这个地址的命令的（开头是 `curl`、`wget`、`http` 等，可带 `$`，变更表 006 第二十节）、引号里只有这一个地址的，当普通地址；前两种因此照样过引用行与引号那一道（引号按整段行内代码连反引号看），起草把那个代码区间标成 `quoted` 的也算。已知认不出的：ssh 把口号写在 `-p` 后面的（变更表 006 的 20.7）。
  - 起草指认为参考资料的、没有指认的地址照样默认进：人写在题面里的地址就是人批的，模型的指认只用来多认出引用材料，不用来放行。所以起草不可用、按原话直开时得到的表与规则，同起草可用而没有标任何引用时的相同。
  - 进了范围的地址是 `scope` 里的一条 `net` 规则，带来源 `from: {start, end, sentence}`（默认不进而人勾上的另带 `picked: true`），风险照常查风险表（未命中 r2，只作记录，不挡道）。题面地址排在前面，工作区一条在最后。出处账里每条规则一行 `scope[k].pattern`（注“题面第 n 句：开题即可访问”），没进的每个一行 `scope.stated`（注原因）。没进范围的地址区间照旧进材料清单。
  - 人的勾选经 `vet(..., stated={地址: 进不进})`，按地址认（不分大小写），不按下标。没表态的照默认；表了态的照人的，哪怕起草把它认成了引用材料（回车之前人看到的那一行只有机械的那一道）。地址不在题面里、勾了进不了的地址，`stated.BadPick`（起草服务回 400）。这道题不走开题即批时勾选不作数（勾选是回车之前做的，那时还不知道这道题进哪条道），结果里没有那张表。
  - 前置抽取（`POST /v1/drafts/extract`，不调模型）在这项功能生效的部署上也带这张表，只有机械的那一道：新建页回车之前就能列出、勾选。与回车之后按原话直开得到的那张表逐行相同。
  - 开放道的题有了出站规则也不出确认卡（新建页回车前已经逐条列出、可以去掉）。
  - 起草提示只在这项功能生效的部署上多一个角色 `quoted`（`draft.system(kinds, quoted=True)`）；不生效时提示与以前逐字相同。草案里给了 `quoted` 而功能不生效的，按 `reference` 处理。 `quoted` 可以指向只写了一个地址、或是一条连它的命令的行内代码区间（抽取不给它单列地址区间）；代码区间只能标这一个角色。提示里写明“要你去连、照它的要求与它交互的地址不是 quoted”。
  - 不生效的题（判定道、人工验收、班次模型、开关关着、运行时扩权关着）：`vet` 的输出与这一项之前逐字相同。
- 做完模型的题开在部署登记的镜像上（`docs/design/fenjue/17-exec-model.md` §6.3，变更表 006 第十七节）。`Settings.continuous_env` 是 `{base, baseline_ref}`（`baseline_ref` 带开题这一刻的镜像摘要，如 `full@sha256:…`），不从设置文档里读：组装根按部署的镜像给（`scripts/image_registry.py`），每次起草时问一次。给了、`lanes.exec_model = continuous`、这道题进开放道时，开题的 `env` 用它，出处账多一行 `env`（注“做完模型的题：部署登记的镜像，摘要取开题这一刻的”）；没给（撤回到 basic、镜像没建、本机 `pd kaiti`）、班次模型、有判据的题，与这一份之前逐字相同（模板缺省 `basic@1`）。
- `offline.py`：§10 第 3 条的离线读数；练习道判定精确率达到 1.0 是零确认放行的前提。

## 起草服务（第二期）

组装根（`scripts/kaiti_hub.py`）把 `KaitiService` 挂在图服务的 `/v1/drafts` 前缀上，只接受人的令牌；图服务不认识它。

- `POST /v1/drafts/extract {text}` → `{text, spans, answers}`：前置抽取，不调模型。答案只报个数。
- `POST /v1/drafts {text, answer?, profile?, draft?, model?, nonce?, overrides?}` → 校验结果、区间表（UTF-16 下标）、待登记的材料（正文与 sha256）、带 `"$answer"` 占位的批次。交回 `draft` 即不调模型，只重新校验；`overrides` 是确认卡上的人改（`risk`、`usd_milli`、`wall_s`），改过的出处记"人"，不再是练习道候选，超过单题硬顶直接 400，不替人裁剪。
- 零确认一律关（第三期信封已进内核但休眠，开关的打开等测试方的精确率读数）：`lane` 只有 `confirm` 与 `refuse`。答案来自原文答案行时回传一次（`secret`），前端只拿它写保密库；答案栏里的不回传。
- 不持有令牌、不写图服务、不写保密库：前端用人的令牌依次 `PUT /v1/blobs`（三方核对哈希）、`PUT /v1/vault`、`POST /v1/problems`。
- 起草模型：`kaiti.draft` 取 `heuristic`（演示起草，不调模型；假 CLI 后端的缺省）、`messages` 或 `off`。`messages` 每次起草按设置解析（宪章 Q28）：档案取 `profile`（确认卡的“起草用”，只许已登记的档案名，未登记即 400），缺省取角色路由的“起草”；端点、模型 id、密钥槽都来自档案，密钥从钥匙环那个槽位取（`KaitiService(pick=…)`）。槽位空着时才用 `kaiti.token_env`（缺省 `PD_DRAFT_TOKEN`）兜底，这是过渡期做法；密钥写进配置文件即报错。起草的花费还没有经端点代理计量（“开题”账户待做）。
- 设置快照：全栈组装读设置存储（`/v1/settings`）的当前快照，与内核的单题硬顶同源；`kaiti.settings` 文件只用于没有设置存储的独立部署。`KaitiService` 收的是取快照的函数。

## 还没有做的

零确认开关的打开（等测试方的精确率读数放行）；端点代理的"开题"账户与钥匙环（同上）。
