# 体质修炼 006：执行模型重做（做到做完为止）

> 上位设计：[17 执行模型重做](./17-exec-model.md)。按 [01 §7](./01-boundary.md#7-体质修炼不经吞噬协议)，碰体质的改动走规格变更表，逐条可否决，由 cz 裁决。
>
> 这一份与以往不同的地方：**它随设计稿先交，代码还没有写。** 位置一栏写的是将要改的文件；证据一栏写的是每条要用什么测试证明，测试名在实现时落定。分期实现时，每一份合并请求带上它涉及的行，把证据一栏换成真的测试名，并报体质改动行数。
>
> **这张表里有放宽。** 01 §7 第 2 条原来写的是“体质修炼只许增强”，先例是体质修炼 004。cz 2026-12-01 裁定（17 的 W1）把这句改成“缺省只许增强；放宽必须由 cz 明文裁决，逐条写明放宽落在哪里、由什么兜住、怎么撤回”。下面标“放宽”的各条都在第二节照这三问回答，裁决见第六节。
>
> **实现进度。** 一期 1a（内核，006-1 到 006-6）已实现：这六条的证据一栏已换成测试名，行数见第四节；实现时定下的三处细化写在第七节（每处写了问题、选项、推荐、不选会怎样），等 cz 点头。其余各条仍是“将要改”。
>
> 编号 `006-n` 只在本表内使用。“体质路径”指 `fenjue/…/lianhua.py` 的 `KERNEL_PATHS`：`graph/src/`、`executor/src/`、`watchdog/src/`、`qicao/src/`、`judgebox/`，以及适配层的 `proxy.py`、`keyring.py`、`creds.py`。

## 一、变更表

所有条目只对开题事件里带 `exec_model: "continuous"` 的题生效（006-1）。不带这个字段的题，包括全部旧日志、严格道、练习道、分析引擎的任务，行为逐字不变。

### 一期

| # | 体质项 | 变更 | 位置（代码） | 理由 | 性质 |
| --- | --- | --- | --- | --- | --- |
| 006-1 | T4 | `open_problem` 的事件体加可选字段 `exec_model`，取值 `continuous`，由 `validate` 从只读配置抄入（与 `wall_mode`、`idle_close_s`、`gongfa` 同一个做法）；只有开放道的题会被抄入。不进等级、消费门与画像 | `graph/…/reducer/problem.py`、`common.py`（`Config`）、`state.py`、`wire_schema.py` | 新旧执行模型要能按题区分、能回滚、能在三路对照里重跑旧的一臂；重放不读设置 | 增 |
| 006-2 | T4 | `/work`：带 `exec_model` 的题不再按 `OPEN_RELAYS` 限制求解会话的个数。这一轮没交付、没叫停、没有要等的求助、剩余预算够一次预留时，给 `solve` | `graph/…/work.py`（`open_work`） | 接力上限与预算、时间都无关，到了之后任务没有人做，也没有人被告知 | 放宽 |
| 006-3 | T3、T4 | 花费到顶或墙钟到点而这一轮没有交付时：哮天犬照旧终止在途会话，但不关题；`/work` 给一条 `human` 项，原因 `exhausted`，带到了哪条界限（`axis`）。**内核不读时钟**：金额与 token 的界限从账里的余量派生（没有在途求解会话，求解会话能用的余量低于收尾保留，即上限的 10%；开了复核的题让出验证份额里没花的部分）；墙钟到点由哮天犬记一条到点标记，用现有的事件种类 `budget_mark`（只许 `mark: 100`、`axis: wall_s`，一轮一次，内核按这条事件的 ts 核对墙钟确实用完），哮天犬因此多一种提议。等人的四种状态（已交付、预算或时间用完、叫停、求助等待）闲置期满都照旧自动关；外部时限到点照旧关题。人叫停后没有交付的，原因从 `stalled` 细分为 `halted`。`follow_up` 放宽：`exhausted` 与 `halted` 两种状态下，这一轮没有交付也能提交（事件体不带 `after_delivery`，带 `resume`）；预算用完的必须附追加预算，只是墙钟到点、钱还够的不必（追问即开始新的一轮，墙钟从它起算，现状）。`follow_up` 的事件体加可选字段 `budget_add_tokens`（正整数），只用于带字段、开题时设了 token 上限的题：追加后 token 余量不低于新上限的 10%，与金额同一条规则；受限的是 token 而没有附它的追问拒掉（`over_budget`），消息里写明受限的是 token。token 一轨目前没有单题硬顶 | `watchdog/…/dog.py`、`graph/…/work.py`、`reducer/deliver.py`（`_v_follow_up`）、`reducer/close.py`（`_v_budget_mark`）、`reducer/__init__.py`（`_who`）、`reducer/lease.py`（租约的起止时刻）、`wire_schema.py`；权能矩阵 `fenjue/…/tables.py` 随之多一格 | 今天到界限而没交付就关题，执行环境随之销毁，人想追加预算接着做无从接起；叫停后没有交付的，与“接力用完”在界面上是同一个词，人也无从让它继续。墙钟到点要进账：不然没有会话在途时到点，账里什么都没有，读端也收不到通知 | 增与放宽 |
| 006-4 | T4 | 新的派生函数 `run_state(state, pid)`：纯函数，从状态算出任务此刻处在哪一种写明的状态（17 §3.1）。进任务视图（状态视图的 `run`）。七种：`working`、`scheduling`、`retrying`、`asked`、`halted`、`exhausted`、`delivered`；`/work` 与它是同一个派生 | `graph/…/work.py`、`views.py`、`wire_schema.py`、`contract.py` | 任务页顶部显示的状态必须由内核派生，不由前端推断 | 增 |
| 006-5 | T4 | 新事件种类 `ask`：席位 `solve` 可提交，字段 `question`、`tried`、`needs`、`wait`。`hint` 加可选字段 `answers`（所答求助的编号）。有未答的 `wait: true` 的求助时 `/work` 不给 `solve`，给 `human` 项，原因 `asked`（不要等的求助也给一条，只是不拦派工）。一道题同时至多挂 8 条没答复的求助；停下等人的求助必须写 `needs`。要等的求助在等人时不算墙钟（会话还在途的那段照算）。追问开始新的一轮，之前没答的求助随之作罢 | `graph/…/reducer/ask.py`（新文件）、`reducer/__init__.py`（`_who` 与分派）、`intent.py`（`_v_hint`）、`work.py`、`views.py`；权能矩阵 `fenjue/…/tables.py` 随之多一格 | 求助不是交付：任务不结束，人答了接着做。“明说卡住”要在账里，才看得见、查得到 | 增 |
| 006-6 | T2 | 带 `exec_model` 的题不计 `scope_request_quota` | `graph/…/reducer/grants.py` | 一个循环可以跑几小时；每会话 4 次的配额让第 5 个地址无从申请 | 放宽 |
| 006-7 | T2 | 题面里字面出现的服务地址，开题时进 `Problem.scope`：公网地址为 `net`，那台电脑的回环地址为 `host`。每条规则加可选的来源字段 `from`（题面的区间）。`vet()` 逐条字面核对：原文里没有的地址不收。焚决自己的保留端口照旧不开。**落在引用材料里的地址默认不进范围**（日志、报错、别人发来的文本里出现的地址不是人写给智能体去访问的）：起草可用时按起草指认的区间是否标为引用材料，按形状识别时按地址所在的句子是否在引号或代码块里；人在新建页勾上的才进。**开题之后任务页固定列出**“开题时即可访问：〈地址〉（题面第 n 句）”，读的就是规则的 `from`，与新建页那一行同一份数据，直开、经接口开题、从平台导入的题都一样 | `qicao/…/vet.py`、`graph/…/reducer/problem.py`、`state.py`（`ScopeRule`）、`views.py`（任务视图带出 `from`） | 人把地址写进题面并开题，就是人对它的批准。今天题面写明的服务也要逐个申请 | 放宽 |
| 006-8 | T2 | 规则的地址形状加两种：端口段 `主机:低-高`、整台主机 `主机:*`。这两种只接受来自人的（题面、扩权卡上人改写的）；会话申请里出现即拒。那台电脑（回环）的整机通配同样只给人写。焚决自己的保留服务口在端口段内与整机通配内都硬拒 | `graph/…/resources.py`（`RESOURCE_REQUESTABLE`）、`reducer/grants.py`、`executor/…/compile.py`（`split_address`） | 服务的端口会变（平台每重建一次实例换一个口）。这一条修订异议 006 第 1 项“出站放行到端口为止” | 放宽 |
| 006-9 | T2 | 带 `exec_model` 的题：人批过的规则一律编入求解会话的执行环境，不再因为规则的风险标注高于会话的风险上限而不编。风险标注保留为记录，二期起另用来决定哪些目的地要人批 | 会话的编译上限在适配层（`tools.py` 的 `solve_ceiling`，不是体质路径），`executor/…/compile.py` 的 `compile_spec` 不改。体质一侧只有一处随之变化：宿主回环第一步（#184）给扩权卡加的“人标 r1 或 r2”，在带 `exec_model` 的题上不再决定开不开（`graph/…/reducer/grants.py`） | 人点了批准而环境里不开，是这次的墙之一 | 放宽 |
| 006-10 | T2 | 执行层的出口网关：每个任务一个，执行环境的全部出站经它。一期按白名单放行：`Problem.scope` 里已批未撤的 `net` 与 `host` 规则，加设置层“包源”表里的地址。名字解析经网关。焚决的口、宿主的其他口、私网与链路本地地址缺省拒 | `executor/…/runtime.py`、`gate.py`、`compile.py`（`ExecSpec` 加档位） | 互联网出站今天没有执行手段（“M0 只支持本机题目容器作为出站目标”），批了也开不了，包也装不了 | 增（补上缺的执行手段；`packages` 档位相对零出站是放宽） |
| 006-11 | T2 | 执行容器内以 root 运行，能力集从“全部丢掉”改为只留装系统包所需的七项（改属主、越过权限检查、属主操作、保留置位、切用户、切组、发信号；17 §6.4）；`no-new-privileges` 保留；其余隔离不动。每条命令之后把这条命令期间新建或改过的、管理员属主的文件改回会话后端的用户；新建文件的权限掩码由执行层自己定 | `executor/…/runtime.py`（`_launch_steps`） | 系统包装不了；“镜像里没有就装”是最主要的退路 | 放宽 |
| 006-12 | T3 | 执行环境按任务：容器按题打标签，寿命从第一次派工到关题，不再由 `Limits.wall_s` 决定；等人时休眠（停而不删）、再派工时唤醒；不在了自动重建；执行层重启后按题认领；孤儿清扫加“题已关或不存在”的判据。资源上限（核数、内存、进程数）由设置层给值。休眠会杀掉在跑的后台任务：它们的留档照常登记为 exec 类，结束方式记“因环境休眠中止”，唤醒后的第一条工具返回里说明 | `executor/…/runtime.py`、`compile.py`（`Limits`）、`watchdog/…/dog.py`（清扫的调用） | 环境到 600 秒自己消失，之后命令全部失败、无人重建。休眠中止要单记一种结束方式，量具才能把它算进摩擦，而不是算成解题的命令失败 | 改（寿命放宽；清扫判据是增） |
| 006-13 | T3 | `exec` 到了等待时限不杀，转为后台任务；新增后台任务的起、查、等、停。后台任务的输出仍由执行层进程在容器外采集，结束时登记为 exec 类，出处记“后台”；运行中读到的尾部不登记 | `executor/…/runtime.py`、`capture.py`、`contract.py` | 60 秒到时即杀，稍长的计算做不了 | 增 |
| 006-14 | T3 | 环境类失败的结构化原因码：`exec` 的结果加结束方式与原因（环境没了并已重建、转后台、被出口拦下、内存上限、因环境休眠中止）。`SandboxGone` 在带 `exec_model` 的题上由执行层接住并重建，不再向上抛成内部错误 | `executor/…/runtime.py`、`contract.py` | 模型拿到“内部错误”不知道发生了什么；量具也要靠原因码数摩擦 | 增 |

### 二期

二期里 006-15（计划）最先落地：进度板在压缩接续与子任务之前交审（17 §14）。006-17 落地前，风险一节单独交 cz 审（17 的 W7）。

| # | 体质项 | 变更 | 位置（代码） | 理由 | 性质 |
| --- | --- | --- | --- | --- | --- |
| 006-15 | T4 | 新事件种类 `plan`：席位 `solve` 可提交；题的记录里存当前计划（项的编号、标题、状态、一句话、可选的留档引用），每次更新一条事件。校验只做机械的：状态取值、字数、引用存在且属于本题。计划是 authored 类的内容，不进等级、不影响终态。`hint` 的 `about` 可以指计划项 | `graph/…/reducer/`（新文件）、`reducer/__init__.py`、`state.py`、`views.py`、`wire_schema.py` | 进度板是人看“停没停、卡在哪”的地方，应当在账里、可回放 | 增 |
| 006-16 | T4 | `/work` 给出带目标的 `solve` 项（目标是计划项的编号，由主循环标记为“交给子任务”的项）。带目标的求解会话不能 `deliver`，只能更新自己那一项的计划 | `graph/…/work.py`、`reducer/lease.py`、`reducer/deliver.py`、`reducer/__init__.py`（`_who`） | 子题并行；预留仍与租约原子；最终答案只有一个出口 | 增（权能上是收窄：子任务少一项权能） |
| 006-17 | T2 | 出口网关的 `open` 档位：公网出站放行，逐条记访问账；拦三类（任务范围之外的、风险表里标 r2 的、任务声明禁止的）。带 `exec_model` 的题上，风险表未命中的 `net` 目的地从“按 r2、要人批”改为“放行并记录” | `executor/…/runtime.py`、`gate.py`、`compile.py`、`graph/…/reducer/grants.py`（`risk_of` 的缺省） | “先记录，超出授权才拦” | 放宽 |
| 006-18 | T5 | 访问账按段登记进事件账：出处类别 exec（它是执行层在环境之外采集的），成链，可回放 | `executor/…/runtime.py`；登记走现有的 `register_artifact`，内核不改 | 出站放开之后，账是唯一的事后依据 | 增 |

### 三期

| # | 体质项 | 变更 | 位置（代码） | 理由 | 性质 |
| --- | --- | --- | --- | --- | --- |
| 006-19 | T2 | `open_problem` 的事件体加可选字段 `net`（`declared`、`packages`、`open`），人在开题时可以选比缺省更严的。执行层照它编；申请超出声明的地址当场拒，原因“任务声明了不许”。声明管到模型端点的服务端工具：声明是 `declared` 或 `packages` 的任务，会话的工具面里不给联网搜索与网页抓取（这一半在适配层，不是体质路径），处境里照实说（17 §7.6） | `graph/…/reducer/problem.py`、`grants.py`、`executor/…/compile.py` | 任务自己声明的限制（例如不许上网查答案）要能落到执行上 | 增（更严） |

### 不在本表里的（功法、工作台、量具，各自随所在的合并请求）

- 提示词重写、原地续接、没有轮数上限、处境同源、指导送达、反复失败的提醒、停滞判定在工具调用在途时不计（`session.py` 的 `stall_s`）：适配层与 `adapter/prompts/`，功法 `h1.solo@3`、`h3.base@3`。
- 故障退避、带目标的派工：司南，功法 `h2.sinan@3`。
- 压缩接续与 `checkpoint`：适配层，功法 `h4.carry@1`。模型登记表加“上下文窗口”一栏是设置层的数据。
- 顶部状态条、进度板、访问一栏、新建页“开题后直接可以访问”一行：`web/`。
- 镜像 `full` 与它的清单：镜像目录与组装配置。
- 摩擦等三项读数、原形臂的“能力完整”一档：`liangju/`、`eval/`，量具，单独合入。

## 二、三问（01 §7 第 2 条），逐条

“更严在哪”一栏对放宽的条目照实写“放宽”，并回答落在哪里、由什么兜住、怎么撤回。

| # | 比现有的强制点更严在哪里 | 哪些既有路径会因此被拒 | 旧事件回放是否逐字节不变 |
| --- | --- | --- | --- |
| 006-1 | 不涉及强弱：只多记一个字段 | 没有 | 是。字段可选；旧事件没有它，读端推为班次模型 |
| 006-2 | **放宽。** 落在：开放道求解会话的个数。兜住：题的预算硬顶与墙钟不动（T3），预留与租约仍原子；人随时能叫停。撤回：设置 `lanes.exec_model` 指回 `shifts`，新题不再抄入 | 没有 | 是。`/work` 是派生，旧题没有字段，仍按 `OPEN_RELAYS` |
| 006-3 | 不关题是**放宽**：落在到界限而没交付的题不再自动进终态。兜住：会话照样被终止，硬顶一分不多花；预算用完的要继续必须由人追加预算，追加后的预算仍受单题硬顶管；闲置期满自动关。撤回：同 006-2。另一面是更严：这种状态必有一条人项，看得见；到点标记只有哮天犬的令牌能提交，内核按事件的 ts 核对，早了不收，一轮只收一次 | 哮天犬在别的题上、或墙钟没用完时提交到点标记，拒（新增的拒绝） | 是。只对带字段的题改；旧题照旧关题，`stalled` 照旧 |
| 006-4 | 不涉及强弱：只读的派生 | 没有 | 是 |
| 006-5 | 更严的一面：求助进账，带凭据遮盖；有要等的求助时不再派工。权能上给 `solve` 席位多一种提议 | 没有 | 是。新种类旧日志里没有；`hint.answers` 可选 |
| 006-6 | **放宽。** 落在：申请的次数。兜住：申请不是授权，批准仍只来自人或确定性名单；每条申请进账；人拒过的地址在这道题里不能再申请（现状）。撤回：同 006-2 | 没有 | 是。`validate` 只对带字段的题跳过配额 |
| 006-7 | **放宽。** 落在：题面里字面出现的地址，开题时就在授权范围里。兜住：地址必须字面在原文里，模型写不出原文没有的；开题是人的令牌提交的；新建页回车前按句逐条列出、可去掉；引用材料里的地址默认不进；开题之后任务页固定列出同一份数据，人可以当场撤销；焚决的保留端口硬拒；来源进账。撤回：设置项关掉后题面地址照旧只当材料 | 没有 | 是。`from` 可选；`vet()` 在提交之前运行 |
| 006-8 | **放宽。** 落在：一条规则可以盖一段端口或整台主机。兜住：只接受来自人的；卡上与新建页写明盖到哪；保留端口在段内与整机通配内照样硬拒。撤回：不写端口段即可；形状开关可关 | 会话申请里写端口段或通配的，拒（新增的拒绝） | 是。旧规则都是 `主机:端口`，照旧解析 |
| 006-9 | **放宽。** 落在：人批过的规则在求解会话里一律生效。兜住：批准仍只来自人；`host` 仍一事一卡；撤销即时生效（热撤不动）。撤回：同 006-2 | 没有 | 是。`grant_scope` 的事件体形状不变；旧题的编译上限照旧 |
| 006-10 | 补上缺的执行手段。相对今天“什么都出不去”，`packages` 档位是**放宽**：落在包源表里的地址。兜住：出站仍只有网关一个出口；包源是人维护的表；环境里没有密钥；焚决的口、宿主其他口、私网缺省拒。已知局限：放行落在地址上，与包源同址的别的站点知道地址就连得上（cz 2026-12-01 定：一期接受并写明，不走缓存代理；17 §7.2）。撤回：档位指回 `declared` | 没有 | 是。执行层不写事件；规则的编译结果对旧题不变 |
| 006-11 | **放宽。** 落在：容器内的用户与能力集。兜住：能力只留装包所需；`no-new-privileges` 保留；不给 Docker 套接字；不挂宿主目录（工作区除外）；隔离网关不动；资源上限不动；Linux 上建议用户命名空间映射。撤回：按题或按部署关掉，退回只许 pip | 没有 | 是。不涉及事件 |
| 006-12 | 寿命是**放宽**：落在容器活多久。兜住：题的墙钟与预算仍由哮天犬执行；等人时休眠；关题销毁；清扫多一条判据，比今天更能收回孤儿；休眠中止的后台任务照常留档并单记结束方式。撤回：同 006-2 | 没有 | 是。不涉及事件 |
| 006-13 | 不削弱：留档仍由容器外采集、仍是 exec 类。运行中的尾部明确不是留档 | 没有 | 是。登记走现有操作；出处多一个取值，旧出处不变 |
| 006-14 | 更严：环境类失败如实报原因，并且进记录 | 没有 | 是 |
| 006-15 | 不涉及强弱：多一种 authored 类的记录，不能当依据 | 没有 | 是。新种类 |
| 006-16 | 更严的一面：带目标的求解会话不能交付 | 带目标的会话提交 `deliver`，拒（新增的拒绝） | 是。旧租约没有带目标的 `solve` |
| 006-17 | **放宽，本表里最大的一条。** 落在：公网出站缺省放行。兜住：只有一个出口，逐条有账；环境里没有密钥；焚决的口硬拒；宿主其他口与私网仍要授权；对外发送类的目的地在名单里要人批；任务可声明更严；评测题与严格道不受影响。做不到的照实写在 17 §7.5：加密连接看不到内容。撤回：档位指回 `packages` 或 `declared`，一个设置项 | 没有（名单里的目的地以前按 r2 要人批，现在仍要人批） | 是。`risk_of` 的缺省只对带字段的题改；规则写入时的风险照旧抄进事件体，重放不重算 |
| 006-18 | 更严：多一本账 | 没有 | 是 |
| 006-19 | 更严：任务可以把自己关得比缺省更紧 | 超出声明的申请，拒（新增的拒绝） | 是。字段可选 |

## 三、证据（实现时逐条补上测试名）

| # | 要证明的 | 用什么证明 |
| --- | --- | --- |
| 006-1 | 开放道新题抄入字段；严格道不抄；设置指回 `shifts` 后不抄；提交体里给的不认；旧日志逐字节回放 | `graph/tests/test_exec_model.py`：`test_exec_model_is_copied_at_open_only_for_the_open_lane`、`test_exec_model_in_the_proposal_is_not_accepted`、`test_an_unknown_exec_model_in_config_is_an_assembly_bug`、`test_tasks_without_the_field_replay_to_the_same_bytes`（同一串事件在改动之前的内核上算出的状态哈希钉在测试里）。设置层：`tests/integration/test_settings_keys.py::test_lanes_exec_model_is_optional_and_defaults_to_shifts`。黄金日志：已冻结的 13 份照旧逐字节回放（`tests/fenjue/test_t4_zhang.py`），新增 `tests/fenjue/goldens/exec_model.json`（22 份做完模型的日志） |
| 006-2 | 带字段的题连续 8 个求解会话未交付，`/work` 仍给 `solve`；不带字段的题第 5 个之后仍是 `stalled` | `test_exec_model.py`：`test_sessions_keep_being_dispatched_past_the_old_relay_limit`、`test_failed_sessions_show_as_retrying_and_are_still_dispatched`。不带字段的：`graph/tests/test_open_lane.py::test_work_offers_only_solve_and_relays_up_to_the_limit`（原样通过） |
| 006-3、006-4 | 性质测试：任意合法事件序列下，没关的带字段任务 `run_state` 有值、落在七种之一，并且有在途的求解租约或 `/work` 非空；`/work` 给 `solve` 当且仅当状态是正在安排或正在重试。到界限而没交付：会话被终止、题没关、人项是 `exhausted`、预算用完时不附追加预算的追问被拒、附了的受理并重新派工；token 用完时不附 token 追加（或只追加金额）的追问被拒并写明是 token、附了的受理、重新派工、租约发得出来；任意事件序列下追问一旦被受理，任务就动起来（有会话在途或 `/work` 给 `solve`），三条界限都一样；不带字段的题照旧关题 | 性质测试（60 个种子各 120 步的随机序列）：`test_i_run_holds_on_any_event_sequence`、`test_the_random_walk_reaches_all_seven_states`；设了 token 上限的题上另 40 个种子各 200 步：`test_an_accepted_follow_up_always_gets_the_task_moving`、`test_the_follow_up_walk_reached_every_limit_and_every_kind_of_follow_up`（去掉 token 那条检查，这一条当场红）。token：`test_follow_up_after_tokens_run_out_needs_a_token_add_and_then_work_resumes`、`test_a_token_add_is_only_for_continuous_tasks_that_have_a_token_cap`、`test_token_room_is_checked_on_a_follow_up_after_delivery_too`。内核：`test_budget_out_without_delivery_goes_to_the_human_as_exhausted`、`test_with_review_on_the_unspent_verify_share_is_not_the_solvers_to_use`、`test_follow_up_after_budget_out_needs_more_budget_and_resumes`、`test_wall_out_is_marked_by_the_watchdog_and_checked_against_the_event_time`、`test_follow_up_after_wall_out_starts_a_new_round_with_a_fresh_wall`、`test_wall_out_mark_is_refused_after_a_delivery_and_on_other_tasks`、`test_halt_without_delivery_is_halted_and_follow_up_continues`、`test_follow_up_without_delivery_must_have_seen_the_stop`、`test_follow_up_without_delivery_is_still_refused_while_it_is_working`、`test_exhausted_wins_over_halted_and_delivery_wins_over_everything`、`test_run_state_is_only_for_open_continuous_tasks_that_are_not_closed`、`test_status_view_carries_run_state_asks_and_resume`、`test_waiting_since_covers_every_way_of_stopping_on_the_human`。哮天犬（`watchdog/tests/test_exec_model_dog.py`）：`test_wall_out_stops_the_session_marks_it_and_does_not_close`、`test_wall_out_with_nobody_working_is_still_marked`、`test_budget_out_stops_the_session_and_does_not_close`、`test_follow_up_with_budget_resumes_and_the_new_round_has_its_own_wall`、`test_every_way_of_waiting_on_the_human_idle_closes`、`test_halt_still_stops_the_session_after_the_grace`、`test_the_external_deadline_still_closes`、`test_the_shift_model_still_closes_at_the_wall`。权能矩阵：`tests/fenjue/test_tables.py`（逐格比对） |
| 006-5 | 求助进账；`wait: true` 时不派工；`hint` 带 `answers` 后重新派工；别的席位、别的题、结束了的租约提交 `ask` 被拒；等人时不算墙钟。凭据遮盖在适配层，随 1e | 内核：`test_a_waiting_ask_stops_dispatch_until_the_human_answers`、`test_a_non_waiting_ask_does_not_stop_the_work`、`test_ask_is_only_for_the_in_flight_solver_of_a_continuous_task`、`test_ask_fields_are_checked_mechanically`、`test_unanswered_asks_are_capped`、`test_hint_answers_must_name_open_asks_of_this_task`、`test_a_follow_up_drops_the_asks_of_the_round_before`、`test_waiting_for_the_human_does_not_run_the_wall_clock`、`test_a_non_waiting_ask_does_not_pause_the_wall_clock`；哮天犬：`test_waiting_on_an_ask_does_not_run_the_wall_and_idle_closes`。畸形提议体的护栏 `graph/tests/test_malformed.py` 补了 `ask`、带 `answers` 的 `hint`、到点标记、没有交付时的追问四种样本。适配层（`adapter/tests/test_task_env_session.py`）：`test_ask_human_goes_into_the_ledger_with_the_credentials_masked`（原话里的令牌写进求助被遮掉；停下等人却不写需要什么被内核拒；多余字段被拒；之后 `/work` 给人一条 `asked`） |
| 006-6 | 带字段的题第 5 次以后的申请照常受理，人拒过的地址仍不能再申请；不带的仍 `quota_exceeded` | `test_scope_requests_are_not_capped_per_session`、`test_scope_request_quota_still_applies_to_the_shift_model` |
| 006-7 | 原文里有的地址开题即在范围里、来源指到区间；原文里没有的不收；保留端口不开；起草不可用时按形状识别的结果相同。引用材料里的地址不进范围：两条识别路径各一条（起草标为引用的区间；引号里、代码块里的句子），人勾上的才进。按原话直开、经接口开题、从平台导入的题，开题后任务视图都带出“开题时即可访问”的地址与题面第几句，并与开题事件里的规则逐条一致 | 起草服务（`qicao/tests/test_stated.py`，50 条）。原文里有的进、来源指到区间：`test_stated_addresses_are_in_scope_at_open_and_point_back_into_the_statement`、`test_the_table_lists_every_literal_address_with_its_default`。原文里没有的不收：`test_property_every_rule_is_literally_in_the_statement`（200 轮随机题面、随机指认、随机勾选，进了范围的每个地址都能从来源区间里逐字读出来）、`test_a_draft_cannot_name_an_address_that_is_not_in_the_text`。引用材料不进，两条路各一条：起草标的 `test_a_drafted_quoted_span_is_off_by_default_and_everything_else_is_on`；引号、引用行、代码的形状 `test_in_quote`、`test_inline_code_with_more_than_the_address_is_quoted_material`、`test_the_mechanical_check_still_runs_when_drafting_works`。人勾上的才进：`test_the_person_can_tick_quoted_ones_and_untick_the_rest`、`test_bad_picks_are_refused`。按形状识别的结果相同：`test_raw_and_drafted_agree_when_the_draft_marks_nothing`。撤回与不生效的题逐字照旧：`test_switched_off_the_output_is_what_it_was`、`test_judged_tasks_are_untouched`；起草提示 `test_the_prompt_mentions_quoted_only_when_asked`。起草服务的接口：`test_service_returns_the_table_in_utf16_and_the_batch_in_code_points`、`test_service_takes_picks_and_refuses_bad_ones`。内核（`graph/tests/test_scope_from.py`，25 条）：`test_rules_written_at_open_keep_where_they_came_from`、`test_the_task_view_carries_it_and_matches_the_open_event_rule_by_rule`（视图与开题事件逐条一致）、`test_a_badly_formed_origin_is_refused_at_open`、`test_requests_and_intents_cannot_carry_an_origin`、`test_the_kernel_stores_it_and_reads_nothing_from_it`、`test_without_an_origin_events_and_state_are_what_they_were`。全栈（`tests/integration/test_stated_grants_e2e.py`，执行层是进程内替身）：`test_a_stated_address_is_open_from_the_first_session`（按原话直开，第一个会话的规格里就有这个地址，没有申请也没有卡；视图与开题事件逐条一致；撤销后重编的规格里没有它）。设置项：`tests/integration/test_settings_keys.py::test_grants_statement_is_optional_and_defaults_on`、`test_pd_turns_stated_addresses_off_and_the_draft_service_follows`。**还欠三样**（见 11.10）：保留端口那一条（保留口在那台电脑上，这一版那台电脑上的地址一律不进，见 11.5）；网页测试（新建页一行与任务页一栏）随网页那一份；从平台导入的题今天不走做完模型，没有可列的 |
| 006-8 | 人写的端口段与整机通配生效；会话申请端口段或通配被拒；**端口段内的保留服务口硬拒，整机通配内的保留服务口也硬拒**（两样各一条，那台电脑的回环通配单独一条） | 内核（`graph/tests/test_scope_spans.py`，41 条）：人写的生效 `test_a_human_opens_a_continuous_task_with_a_port_span_and_a_whole_host`、`test_a_human_may_ask_for_a_span_and_it_always_goes_to_a_card`、`test_on_the_card_the_human_widens_the_port_that_was_asked_for`；会话与 Intent 里出现即拒 `test_a_session_cannot_ask_for_a_span_or_a_whole_host`、`test_an_intent_cannot_carry_a_span_in_needs_scope`、`test_the_graph_cannot_file_or_widen_one_either`；开关与题的种类 `test_the_switch_must_be_on_and_the_task_must_run_to_completion`；改宽的规矩 `test_widening_stays_on_the_same_host_and_covers_what_was_asked`、`test_the_risk_is_looked_up_again_for_what_it_was_widened_to_and_only_goes_up`；不写时逐字节不变 `test_with_the_switch_off_events_and_state_are_what_they_were`。开题时三种形状都不是的地址拒 `test_an_address_that_is_none_of_the_three_shapes_is_refused_at_open`，Intent 的 `needs_scope` 里同样拒 `test_an_address_that_is_none_of_the_three_shapes_is_refused_in_needs_scope`（接线那一份，16.10），会话申请整串匹配 `test_a_session_request_must_match_the_whole_string`。执行层（`executor/tests/test_egress.py`，真容器）：生效与撤销 `test_a_port_span_and_a_whole_host_open_what_they_say_and_nothing_else`；**段内与整机通配内的保留服务口硬拒，两样各一轮并带对照** `test_the_reserved_ports_stay_shut_inside_a_span_and_inside_a_whole_host`；把整台宿主写进规则也不开 `test_the_host_itself_is_never_reachable_even_when_a_rule_names_it`。解析出的地址到期失效、有流量续 `test_after_a_name_moves_its_old_address_shuts_once_its_time_is_up`；记账集合满了照样放行 `test_a_full_accounting_set_does_not_stop_an_allowed_connection`。两边认的形状一致：`executor/tests/test_compile.py::test_the_kernel_and_the_executor_read_a_span_the_same_way`。**还欠两样**（见 10.9）：那台电脑的回环通配那一条，要等 `host` 规则由网关承接；体质试炼 T2 的做完模型一套，要等适配层接线（1e） |
| 006-9 | 人批的规则在求解会话里连得通；撤销后立即不通 | 适配层：`adapter/tests/test_request_access.py::test_what_a_session_without_an_intent_may_reach`（做完模型的题上求解与复核会话的上限；班次模型与 bootstrap 照旧）。全栈（`tests/integration/test_stated_grants_e2e.py`，执行层是进程内替身，看的是编给执行环境的规格）：`test_what_the_human_approves_on_a_card_opens_whatever_its_risk`（风险表没命中、标 r2 的申请，人批准后求解会话的规格里就有它）、`test_a_stated_address_is_open_from_the_first_session`（撤销后重编的规格里没有）、`test_shift_tasks_and_the_switch_off_are_what_they_were`（班次模型的题上标 r2 的批了照旧不进）。把上限改回去，前两条当场红。热撤这条路本身没有动（`test_runner_realigns_the_live_sandbox`、`executor/tests/test_egress.py` 的热加热撤）。真容器里“连得通”的端到端要等适配层接上任务级环境（1e） |
| 006-10 | 包源连得通、装得上一个包；表外的公网地址不通；焚决的口、宿主其他口、私网不通（“包源”档位下三样各一条）；名字解析不泄到表外（直接去问容器引擎自带的解析器与外面的解析器都被拒）；执行环境给自己的连接打不上放行标记；网关没了执行环境即断网 | `executor/tests/test_egress.py`（真容器；“外面”是一张测试网段的容器网络）：`test_the_package_source_is_reachable_and_a_package_installs_through_it`、`test_nothing_outside_the_table_is_reachable`、`test_the_declared_tier_does_not_open_the_package_source`、`test_the_host_itself_is_never_reachable_even_when_a_rule_names_it`（规则里写了宿主的地址也不通；链路本地不通）、`test_private_addresses_open_only_when_the_rule_writes_the_address_and_never_on_reserved_ports`（“包源”档位下的私网与保留端口）、`test_names_cannot_be_resolved_around_the_gateway_and_the_rules_cannot_be_touched`（解析不外泄、打不上标记、规则与路由改不动）、`test_without_the_gateway_the_environment_has_no_network_and_the_next_use_brings_both_back`；另有热加热撤、休眠让出网络、访问摘要、两道题互不相通各一条。体质试炼 T2 的做完模型一套随接线那一份（1e）。`host` 规则由网关承接、真的公共包源，这一份没有证到，见 9.1、9.7 |
| 006-11 | 系统包装得上（含建系统用户、改属主、设置组位的安装脚本）；容器里改不了网络规则、挂不了设备、建不了设备节点、换不了根、看不到宿主进程；命令写的文件会话后端改得动，会话后端写的文件命令改得动；工作区里的文件很多时，改属主这一步的时间不随文件总数涨（只改这一条命令期间新建或改过的）；新建文件的权限不随机器变 | `executor/tests/test_taskenv_packages.py`（真容器）：`test_commands_run_as_root_with_only_the_seven_capabilities`、`test_a_system_package_with_maintainer_scripts_installs`、`test_what_the_environment_still_cannot_do`（挂载、设备节点、新命名空间、换根、原始套接字、打连接标记、宿主进程）、`test_switching_system_packages_off_drops_every_capability`、`test_what_a_command_writes_belongs_to_the_workspace_owner_afterwards`、`test_only_what_changed_during_the_command_is_given_back`、`test_the_session_side_and_the_command_side_can_change_each_others_files`、`test_new_files_get_umask_022_whatever_the_container_service_uses`、`test_the_ownership_step_walks_but_does_not_rewrite_a_big_workspace`、`test_pip_installs_into_the_workspace_and_survive_a_rebuild`。体质试炼 T2 的做完模型一套随 1e。“不随文件总数涨”见第十二节 12.3 |
| 006-12 | 环境活过 600 秒；换届后装过的包在；外部删掉容器后下一条命令自动重建并说明；休眠再唤醒后文件与包在；休眠时在跑的后台任务：留档登记为 exec 类、结束方式是“因环境休眠中止”、唤醒后第一条工具返回里说明；执行层重启后认领；题关了容器被清 | 执行层真容器测试（`executor/tests/test_taskenv.py`）。寿命与换届：`test_one_environment_per_task_that_no_time_limit_ends`（时限给 1 秒照样活着、启动命令里没有时限、标签是题与数据标识、没有租约标签、第二次派工是同一个容器、装进系统的与工作区里的都在）；真等 620 秒的一条 `test_the_environment_and_a_job_in_it_outlive_the_old_600_seconds`（其间每 30 秒照巡查的样子清扫一轮；要 `PD_LONG=1` 才跑，CI 不跑，合并请求里报跑的结果）。重建：`test_a_removed_container_is_rebuilt_on_the_next_command_and_says_so`、`test_the_agent_can_ask_for_a_rebuild`、`test_an_environment_that_cannot_come_back_is_reported_not_raised`、`test_a_container_service_that_does_not_answer_is_reported_and_nothing_is_torn_down`。休眠：`test_hibernation_stops_without_removing_and_the_next_use_wakes_it`、`test_jobs_running_at_hibernation_are_kept_on_record_and_reported_after_waking`、`test_hibernating_when_idle_never_cuts_a_command_that_has_just_started`、`test_allowed_targets_stay_reachable_across_hibernation_and_rebuild_and_follow_the_scope`。重启与认领：`test_closing_the_executor_stops_environments_and_keeps_them`、`test_a_restarted_executor_adopts_environments_by_task`、`test_a_state_file_that_cannot_be_read_is_treated_as_absent`。清扫：`test_orphan_sweep_never_touches_task_environments`、`test_tend_clears_environments_of_closed_or_missing_tasks_only`、`test_tend_hibernates_only_what_has_waited_long_enough_and_is_not_in_use`、`test_tend_adopts_what_an_earlier_process_left_and_clears_it_once_the_task_is_closed`、`test_what_is_left_of_an_environment_is_adopted_too_and_cleared_once_the_task_is_closed`。资源：`test_limits_take_half_of_what_the_host_has_when_the_host_has_less`、`test_the_container_gets_the_fitted_limits_and_status_says_what_was_halved`。清扫钩子与“这道题现在怎样”（`tests/integration/test_sweep_hook.py`）：`test_the_hook_tends_task_environments_with_the_configured_times`、`test_the_environment_times_are_config_items_with_defaults`、`test_a_fault_in_tending_does_not_touch_the_other_two`、`test_a_fault_in_the_reclaim_does_not_stop_the_tending`、`test_a_fault_in_the_old_sweep_surfaces_after_the_tending_has_run`、`test_one_data_directory_is_one_realm_however_it_is_spelled`、`test_task_state_answers_from_this_instances_books`、`test_a_closed_task_whose_closing_moment_cannot_be_read_is_left_alone`。按租约的沙箱：`executor/tests` 原有的 121 条一条不改，全过。适配层工具测试随 1e |
| 006-13 | 跑 3 分钟的命令转后台、不被杀、跑完有通知、输出登记为 exec 类；运行中的尾部不能当依据（引用它被 `deliver` 的校验拒） | 执行层（`executor/tests/test_taskenv.py`）：`test_a_command_past_its_wait_moves_to_the_background_and_keeps_running`（等待时限给 1 秒的同一条路：到时返回任务号与到此刻的输出、没有留档编号、什么也没登记；任务自己跑完、退出码是它自己的；结束时登记为 exec 类、出处的 `tool` 是 `shell:background`；下一次工具返回里带通知）、`test_background_true_returns_at_once_and_jobs_lists_what_ran`、`test_stopping_a_job_kills_its_whole_tree_and_keeps_the_output`、`test_echo_is_32k_and_says_how_long_the_whole_output_is`。运行中的尾部没有留档编号，所以无从引用。适配层（`adapter/tests/test_task_env_docker.py`，真容器）：`test_a_slow_command_goes_to_the_background_and_its_record_is_evidence`（智能体读到“已转到后台，任务号 j_1……不能当依据”、`artifact` 为空；`jobs wait` 等到它跑完，拿到出处为 `shell:background` 的 exec 类留档，用它当主张的依据交付成功）；`adapter/tests/test_task_env_session.py::test_a_command_past_its_wait_moves_to_the_background_and_the_finish_comes_with_any_tool`（跑完的通知随下一次工具返回带出、只带一次）。真跑 3 分钟的那一条在全栈测试里，随接线那一份 |
| 006-14 | 每种环境类失败的原因码与那句话；不再出现“内部错误：SandboxGone” | 执行层（`executor/tests/test_taskenv.py`）：环境没了并已重建 `test_a_removed_container_is_rebuilt_on_the_next_command_and_says_so`（不抛 `SandboxGone`，回显里没有这个词）；起不来 `test_an_environment_that_cannot_come_back_is_reported_not_raised`、`test_a_container_service_that_does_not_answer_is_reported_and_nothing_is_torn_down`；运行期间没了 `test_a_command_running_when_the_environment_vanishes_ends_as_env_lost`；内存上限 `test_hitting_the_memory_limit_is_a_reason_code_and_the_environment_survives`；因环境休眠中止 `test_jobs_running_at_hibernation_are_kept_on_record_and_reported_after_waking`；转后台见 006-13；取值与摩擦量具一致 `test_the_codes_are_the_ones_the_friction_ruler_reads`。被出口拦下的那一种随 1c。适配层（智能体实际读到的那句话，`adapter/tests/test_task_env_docker.py`，真容器）：`test_what_the_agent_reads_when_the_environment_was_removed`（会话之间被删掉：下一次派工重建、工作区原样、`env status` 记一次重建；会话在跑时被删掉：`ended_by` 为 `not_run`、原因码 `env_rebuilt`、回显是那句人话；两处回显里都没有 `SandboxGone`）；起不来时会话按失败释放、原因写“执行环境起不来” `adapter/tests/test_task_env_session.py::test_an_environment_that_cannot_come_up_releases_the_session_as_failed` |
| 006-15 | 计划的校验与回放（`as_of` 看得到历史上的计划）；别的席位提交被拒 | 内核单测 |
| 006-16 | 两个带目标的会话并行、预留不超分；带目标的会话交付被拒 | 内核单测；全栈并行测试 |
| 006-17 | 公网连得通且每条有账；名单里的被拦并出卡；任务声明 `declared` 时零出站；不带字段的题行为不变 | 执行层真容器测试；体质试炼 |
| 006-18 | 访问账成链、可回放、与网关实际放行的连接一致 | 执行层测试 |
| 006-19 | 声明更严后执行层照编；超出声明的申请当场拒；声明禁网的任务，会话的启动参数里没有联网搜索与网页抓取 | 内核单测；执行层测试 |

每一份合并请求另跑：全部现有测试（班次模型的题一条不改）、冻结的黄金日志逐字节回放、`ci/check_domain_words.py`（红线 3）、`ci/check_deps.py`。

## 四、体质改动行数

实现时逐份报。这一次体质修炼的行数会比以往任何一次都多，原因写在明处：执行模型的三道天花板里，接力上限与环境寿命本来就在体质路径上（`graph/…/work.py`、`executor/…/compile.py`）。

| 份 | 体质路径上的改动 | 其中 |
| --- | --- | --- |
| 1a | 加 611 行、减 29 行（`graph/src/` 15 个文件里的 14 个，`watchdog/src/` 1 个）。其中审读之后为 token 一轨的追问加了 58 行、减 3 行（`reducer/deliver.py` 加 38 减 2，`wire_schema.py` 加 20 减 1，后者是线格式的类型） | `work.py` 约 200 行是做完模型的派生量（状态、余量、墙钟、等人的起点），整段只在带字段的题上走到；`wire_schema.py` 约 60 行是线格式的类型；新文件 `reducer/ask.py` 66 行；哮天犬 43 行 |
| 1b | 加 1065 行、减 22 行（`executor/src/` 4 个文件：新文件 `taskenv.py` 924 行；`runtime.py` 加 26 减 20；`capture.py` 加 74 减 1；`contract.py` 加 41 减 1）。组装层 `scripts/stack.py` 加 54 减 4（不在体质路径上，列在这里是因为清扫钩子在它里面） | `taskenv.py` 整个文件只有任务级环境走到，按租约的沙箱不经过它。`runtime.py` 的改动是四样：`ExecResult` 多三个带缺省值的字段；闸门的启动允许不带租约标签、不带时限；孤儿清扫与退出时的清理跳过带题号的；空的租约号什么也不销毁。`capture.py` 的 `Follow` 是新加的类，原有的 `pump` 没动 |
| 1c（出口网关） | 加 730 行、减 67 行（`executor/src/` 4 个文件：新文件 `egress.py` 442 行；新文件 `gateway.Dockerfile` 13 行；`taskenv.py` 加 258 减 66；`compile.py` 加 17 减 1）。组装层 `scripts/stack.py` 加 21 减 1（不在体质路径上） | `egress.py` 是网关程序，跑在网关容器里，不在执行层进程里；`gateway.Dockerfile` 是它的镜像的构建文件（通用镜像加一个系统包）。`taskenv.py` 的改动是把“每台授权主机一个闸门”换成“每个环境一个网关”，只有任务级环境走到。`compile.py` 是 `ExecSpec` 多两个带缺省值的字段（档位、包源表）；不给这两个参数时编出来的规格与原来逐字段相同。`runtime.py`、`gate.py` 没有改：按租约的沙箱照旧用闸门 |
| 1c（端口段与整台主机） | 加 438 行、减 76 行（含审读后的改动：内核加 14 行，执行层加 46 减 12，见 10.10）。`graph/src/` 9 个文件加 204 减 19：`resources.py`（两种形状与解析）、`contract.py`（一行：把解析函数给执行层的测试对形状用）、`reducer/common.py`（形状开关、收不收的判定）、`reducer/grants.py`（人的申请、卡上改宽、已盖着的不再出卡）、`reducer/problem.py`、`reducer/intent.py`、`state.py`、`views.py`、`wire_schema.py`（后三个是卡上多出的两个可选字段）。`executor/src/` 3 个文件加 234 减 57：`egress.py`、`compile.py`、`taskenv.py` | 内核的改动只在规则写成这两种形状时走到；不写时事件体与状态逐字节不变（有测试）。`compile.py` 加的是 `split_target` 与 `spans` 参数，`split_address` 与缺省的编译结果没有动。`egress.py` 的改动里，记账与放行分成各自的规则这一处对写明端口的规则也生效（行为不变，只是记账的集合满了时不再误拒） |
| 1c（题面地址与批了就开） | 加 386 行、减 48 行（含审读后的改动：`stated.py` 加 12 减 2，`draft.py` 加 5 减 2，见 11.11）。`graph/src/` 4 个文件加 48 减 5：`reducer/common.py`（来源字段的解析）、`reducer/problem.py`（一行：开题时收）、`state.py`、`wire_schema.py`（后两个是类型）。`qicao/src/` 6 个文件加 338 减 43：新文件 `stated.py` 107 行（那张表）、`vet.py`、`service.py`、`draft.py`、`extract.py`、`policy.py`。批了就开在适配层（`adapter/src/` 的 `tools.py`、`session.py`，加 32 减 13），不在体质路径上；设置项的校验与组装根的那一道放行在组装层（`scripts/settings_hub.py`、`scripts/kaiti_hub.py`） | 内核的改动只在开题体里带了 `from` 时走到；不带时事件体与状态逐字节不变（有测试）。`vet.py` 的改动整段在 `Settings.stated_ok` 为真时才走到，为假时输出与原来逐字相同（有测试，三种关法各一轮）。`draft.py` 的起草提示在不生效的部署上逐字不变；`ROLES` 多收一个 `quoted`，不生效时按 `reference` 处理。`extract.py` 加的是一个新函数，原有的抽取没有动 |
| 1d（装包，执行层） | 加 105 行、减 6 行（`executor/src/paoding_executor/taskenv.py` 一个文件） | 执行容器的身份与能力（`_identity`）、建起来之后预置虚拟环境（`_prepare` 与那段外壳脚本）、每条命令之后改回属主（`_own`）、命令外壳里的掩码与虚拟环境、`status` 里装了什么（`_installed`）。全在任务级环境里，按租约的沙箱不经过 |
| 1e（第一份：求解会话接上任务级环境） | 不碰体质路径。改动在适配层（`adapter/src/` 的 `session.py`、`tools.py`、`mcp.py`）与功法（`fenjue/src/`：`h3.base@3` 与存档） | 见第十三节 |
| 1e（第二份：求解会话的做完形态） | 不碰体质路径。改动在适配层（`adapter/src/` 的 `session.py`、`tools.py`、`package.py`、`fakecli.py`，新文件 `situation.py`；新提示词 `adapter/prompts/solve-continuous.md`）与功法（`h1.solo@3` 与存档；引擎的原子表与剖面随之一改） | 见第十四节 |
| 1e（第三份：司南的故障退避） | 不碰体质路径。改动在司南（`sinan/src/paoding_sinan/loop.py`）、适配层（`SessionRecord.tool_calls`）、组装根（`scripts/stack.py` 给钟、两个端点）与功法（`h2.sinan@3` 与存档；引擎的原子表与剖面随之一改） | 见第十五节 |
| 1e（第四份：接线与打开） | 体质一处：`graph/src/paoding_graph/reducer/intent.py` 加 5 行（`add_intent` 的 `needs_scope` 里三种形状都不是的地址当场拒，16.10 第四条）。其余不碰体质路径：改动在组装根（`scripts/stack.py`、`scripts/settings_hub.py`）、本机开题（`pd/src/paoding_pd/kaiti.py` 一处）、司南（`loop.py` 一处）、适配层（`backend.py` 给 CLI 的工具调用上限、`fakecli.py` 认它，16.8）、设置页（`web/`）；契约原文 01 §3 的 T2 一行 | 见第十六节 |
| full 镜像登记与摘要 | 加 8 行、减 1 行（`qicao/src/` 两个文件：`policy.py` 加 3，`Settings` 多一个带缺省 None 的字段 `continuous_env`；`vet.py` 加 5 减 1，开题 `env` 那一处） | 没给 `continuous_env`、班次模型、有判据的题，`vet` 的输出与原来逐字相同（有测试）。内核、执行层、判官没动：`env` 的线格式本来就是两个字符串，内核只抄不解释。其余在组装根（新文件 `scripts/image_registry.py`、`stack.py`、`kaiti_hub.py`）与适配层（`session.py`：按摘要起、清单按实际起的镜像查） | 见第十七节 |
| 伴随服务（评测基建，2026-12-06） | 加 44 行、减 2 行（`executor/src/paoding_executor/taskenv.py` 一个文件，逐行见 19.4） | 没登记伴随服务的部署（缺省），任务级环境的行为与原来逐字相同：`_plan` 多出来的那个条件短路不到，`_mend` 第一行就返回。按租约的沙箱不经过这个文件 |
| 题面里要交互的地址（评测基建，2026-12-06） | 加 28 行、减 5 行（`qicao/src/` 三个文件：`extract.py`、`stated.py`、`draft.py`，逐行见 20.4） | 行内代码的那一条与提示里那一句只在开题即批生效时起作用，不生效的题照旧。主机与端口分开写的那一条是抽取，所有题上都多认出一个地址区间：不生效的题上它照旧按起草的指认走（运行时扩权开着时入口只高亮、执行时申请），从前这种写法连高亮都没有。见第二十节 |

## 五、否决的做法

逐条可否决。几条之间的依赖：

- 否决 006-1：整张表不成立（没有按题的开关）。
- 否决 006-2：做完模型没有了，一期只剩环境与提示词的修补。
- 否决 006-5：求助退回 `deliver` 的 `blocked`（17 的 W4 选 b）。
- 否决 006-7：题面地址照旧逐个申请；006-6 仍可单独成立。
- 否决 006-8：平台实例每换一次口仍是一张卡，“一次跑通”在这类题上做不到。
- 否决 006-11：系统包只在镜像构建时装（17 的 W8 选 b）。
- 否决 006-15：计划只作为适配层登记的产物（17 的 W9 选 b），006-16 随之要另想办法认目标。
- 否决 006-17：停在 `packages` 档位，公网地址照旧申请、人批或进只读白名单。

## 六、裁决

cz 2026-12-01 逐条看过：

- **006-1 到 006-6、006-9 到 006-19：通过。**
- **006-7：通过，补一处。** 开题之后任务页固定列出“开题时即可访问”的地址（一期在结构页顶部，二期在“访问”一栏），与新建页那一行同一份数据，从平台导入的题也一样；引用材料里的地址默认不勾选。已写进变更表、三问与证据。
- **006-8：通过。** 那台电脑的整机通配只给人写；保留的服务口在段内与通配内都硬拒，证据里两样都要有。已补。
- **006-12：通过，补一句。** 被休眠杀掉的后台任务，留档照常登记为 exec 类，结束方式记“因环境休眠中止”。已补（006-14 的原因码随之多一种）。
- **006-17：通过，按 17 的 W7 的顺序。** 落地前风险一节单独交审。

W1（01 §7 第 2 条的原文）、W5（人批过的规则一律编入，修订 2026-11-30 对宿主回环 §12 第 5 条的裁定）同日裁定，见 17 §12.3 与 §18。

通过的是设计。实现时每一份合并请求带上它涉及的行，把证据一栏换成真的测试名，cz 点头才合。

## 七、实现时定下的细化（1a），等 cz 点头

写代码时发现表里没有写到、或者字面上走不通的三处。每一处写四样：问题、选项、推荐、不选的那个会怎样。都已照推荐的做法实现并有测试；哪一条不同意，改回去的代价写在各条末尾。

### 7.1 墙钟到点怎么进账（006-3）

**问题。** 表里只写了“到界限而没交付时不关题，`/work` 给一条 `exhausted`”，没有写内核怎么知道墙钟到了。金额与 token 的界限在账里（`cost` 事件加起来就是），墙钟不在：内核是纯函数，不读时钟。

**选项。**

- a. **把“到点”记成一条事件，用现有的种类。** 哮天犬多一种提议：提交现有的 `budget_mark`，事件体只许 `{mark: 100, axis: "wall_s"}`。内核按这条事件自己的时间核对（这一轮的墙钟确实用完了才收），一轮只收一次，这一轮已经有交付就不收，班次模型的题不收。记在题的 `limits` 里。权能矩阵里哮天犬一行因此多一格。
- b. **读的时候带上时钟去算。** `run_state` 与 `/work` 多一个参数“现在几点”，不加事件，不加权能。
- c. **新增一种事件 `wall_out`。** 做的事与 a 相同，种类表多一项。

**推荐 a。** 不加事件种类，信封不升版；状态仍然只由事件账决定。

**不选 a 会怎样。**

- 选 b：状态变了，账里却没有新事件。等事件的读端收不到通知，任务页会停在“在做”，直到别的事件碰巧到来；同一个 `as_of` 在不同时刻读出不同的状态，回放对不上；`/work` 与 `run_state` 的每一个调用处都要传时钟，内核里从此有了读时间的派生量。
- 选 c：能用，但种类表、视图、线格式、黄金日志各多一类，换来的东西与 a 一样。

**兜住它的是什么。** 哮天犬不能凭这一格让一道题“用完”：时间由内核按事件的时间戳核对，时间戳是图服务盖的，不是提交方给的；没到点的、重复的、交付之后的、班次模型题上的，全部被拒。这条事件不关题、不动钱、不终止会话，只让状态落到“预算或时间用完”，人一追问就恢复。哮天犬原有的两种提议（关题、让租约过期）都比它重。

**证据。** `test_wall_out_is_marked_by_the_watchdog_and_checked_against_the_event_time`、`test_wall_out_mark_is_refused_after_a_delivery_and_on_other_tasks`（内核）；`test_wall_out_stops_the_session_marks_it_and_does_not_close`、`test_wall_out_with_nobody_working_is_still_marked`、`test_the_shift_model_still_closes_at_the_wall`（哮天犬）；`tests/fenjue/test_tables.py` 逐格比对。

**改回去的代价。** 换成 b 要重写派生量与读端点的签名，不是一两行；换成 c 是把同一段校验挪到新种类名下，加一轮黄金日志。

### 7.2 追问要不要一律附追加预算（006-3）

**问题。** 表里写“`exhausted` 状态下的追问必须附追加预算”。但落到这个状态有两种原因：钱花完了，或者只是墙钟到点而钱还够。

**选项。**

- a. **按需要。** 追加之后，求解会话能用的余量不低于新上限的 10%（与判“用完”是同一个数）就收。钱花完的因此必须附，附得不够也拒；只是墙钟到点的不必附，追问本身就开始新的一轮，墙钟从这一轮重新算。
- b. **照字面，一律必须附。** 追加额为零就拒。

**推荐 a。**

**不选 a 会怎样。** 选 b：墙钟到点而钱还够的题，人得象征性地加一点钱才能接着做；预算已经加到单题硬顶的题加不了，这种题墙钟一到就无路可走，只能关。对钱花完的题，b 并不比 a 严：a 里它们本来就必须附，并且要附够。

**兜住它的是什么。** 单题硬顶一分不多花（预留与租约原子，不动）；每一轮的墙钟上限不变，多一轮墙钟要人追问一次，是人的决定；追问必须看过停下的那一刻（`seen.seq` 不早于停下的那条事件）；会话还在途时不收。

**证据。** `test_follow_up_after_budget_out_needs_more_budget_and_resumes`、`test_follow_up_after_wall_out_starts_a_new_round_with_a_fresh_wall`、`test_follow_up_without_delivery_must_have_seen_the_stop`、`test_follow_up_without_delivery_is_still_refused_while_it_is_working`（内核）；`test_follow_up_with_budget_resumes_and_the_new_round_has_its_own_wall`（哮天犬）。

**改回去的代价。** 一处条件加一条测试。

### 7.3 性质测试的口径（006-3、006-4）

**问题。** 表与设计稿（17 §4.6、§14）写“没关的做完模型任务，`run_state` 有值，并且 `/work` 非空”。可是求解会话在途、又没有别的事要人做的时候，`/work` 本来就是空的：没有要派的，也没有要人做的。字面上的性质在最普通的“在做”状态下就不成立。

**选项。**

- a. **细化口径。** `run_state` 有值，并且有在途的求解租约，或者 `/work` 非空。另加一条更紧的：`/work` 给 `solve` 当且仅当状态是“正在安排”或“正在重试”。
- b. **保住字面。** “在做”时也让 `/work` 给一条占位项，表示“有会话在做”。

**推荐 a。** 要证的是“不存在没有会话在做、`/work` 也空的时刻”，a 证的正是它。

**不选 a 会怎样。** 选 b：`/work` 是派工清单，司南与网页都读它；多出一种“不用任何人做”的项，每一个读它的地方都要学会跳过，漏一处就会把占位项当成一件要做的事。班次模型在同样的情形下 `/work` 也是空的，两种模型的 `/work` 从此含义不同。

**证据。** `test_i_run_holds_on_any_event_sequence`（60 个随机种子，每一步之后都查）、`test_the_random_walk_reaches_all_seven_states`（七种状态随机序列都走得到，不是只测了其中几种）。

**改回去的代价。** 只是测试与文档的措辞；选 b 则要改 `/work` 与它的每一个读端。

### 7.4 权能矩阵的两格

上面 7.1 让哮天犬多一格（`budget_mark`）；006-5 的求助让求解席位多一格（`ask`）。两格逐项写在这一份合并请求的说明里（哪一项能力、给不给、为什么、兜住它的是什么）。权能矩阵那个文件在量具表里、又必须与内核逐格相等，它能不能与内核同一个改动，另有一份前置的合并请求单独裁（把它列为可随体质改的量具）。

### 7.5 不改规则、只是记下来的几处

- 设置 `lanes.exec_model` 这一份里已经有了，**缺省仍是 `shifts`**。一期的环境、提示词、网页还没有合入，现在翻缺省等于用新派工配旧会话。翻成 `continuous` 放在一期最后一份里，届时单独写明。
- 做完模型的题上，交付之后的追问也按“求解会话能用的余量”算收尾保留（开了复核时让出没花的验证份额），与 `/work` 判预算用完是同一个数，比班次模型的算法严一点。
- **token 一轨的追问（cz 审读时指出，已修）。** 做完模型的题设了 token 上限、求解会话的 token 余量低于 10% 时，状态是“用完”、界限是 token；原先追问只能追加金额，追问被受理而任务再也不动。现在 `follow_up` 有 `budget_add_tokens`，规则与金额相同；token 没有单题硬顶（配置里只有金额与墙钟的），要加硬顶是另一条变更。班次模型的题与没设 token 上限的题不认这个字段。
- **留给 1e 的一处。** 会话以 `nothing` 正常结束、一次工具调用都没有的，内核不算“正在重试”（它只数以故障或过期结束的租约），状态是“正在安排”。司南要把这一种也按失败退避，不然会一个接一个地起空会话。已写进 17 §4.3 的故障退避。

## 八、实现时定下的细化（1b），等 cz 点头

写执行层这一份时定下的六处。写法同第七节；都已照推荐的做法实现并有测试。

### 8.1 并排加一套，不改原来那一套（006-12、006-14）

**问题。** 表里写的落点是 `runtime.py`、`compile.py`（`Limits`）、`dog.py`（清扫的调用），读起来像是把现有的沙箱改成任务级的。

**选项。**

- a. **并排。** 新文件 `taskenv.py` 里是任务级环境；按租约的沙箱（`launch`、`exec`、`destroy_lease`、`reclaim`）不动，班次模型的题与判官、复核照旧用它。`runtime.py` 只做四处让两套共存的小改。`compile.py` 没有改：`Limits.wall_s` 还在，任务级环境不读它。`dog.py` 没有改：清扫的调用加在组装层已有的清扫钩子里（`scripts/stack.py`），与 2026-11-25 加按租约回收时是同一个做法。
- b. **改原来那一套。** `launch` 按题里有没有 `exec_model` 分两种走法。

**推荐 a。**

**不选 a 会怎样。** 选 b：班次模型的题、判官的洁净容器、复核的容器都经过被改的代码，原有的 121 条执行层测试要跟着动；撤回 006-12 时要把分支一条条摘出来。a 的撤回是不用这个类。

**兜住它的是什么。** 任务级环境的容器照旧 `--cap-drop ALL`、`no-new-privileges`、内部网络加闸门，建网络、起闸门、采集落盘用的是执行器原有的那几个函数，不是另写的一份。

**证据。** `executor/tests` 原有的 121 条一条不改，全过；`test_orphan_sweep_never_touches_task_environments`。

**改回去的代价。** 大：a 换 b 是把 `taskenv.py` 拆进 `runtime.py`。

### 8.2 “后台”与“因环境休眠中止”记在出处的哪里（006-12、006-13、006-14）

**问题。** 表里写“出处记‘后台’”“结束方式记‘因环境休眠中止’”。出处的字段集合是内核定死的（`_EXEC_FIELDS`），加不了字段；`ended_by` 历来只在工具返回里，不进账。

**选项。**

- a. **记在出处已有的 `tool` 字段的取值里。** 前台仍是 `shell`；后台是 `shell:background`；被休眠停掉的是 `shell:background:hibernated`。内核不解释这个字段，只要求是字符串。
- b. **给出处加字段。** 改 `_EXEC_FIELDS`、线格式、黄金日志。

**推荐 a。**

**不选 a 会怎样。** 选 b：内核与线格式再改一次，旧日志里的出处少一个字段，回放要兼容两种形状。a 的代价是读这个字段的地方要认前缀：网页结构页现在按 `tool === "shell"` 显示“模型撰写的脚本”，要改成认 `shell` 开头（放在 1f）；在那之前后台任务的留档会显示成“类型化工具 shell:background”，字面不对，但不影响留档本身。

**兜住它的是什么。** 这个取值是执行层写的，不是命令或模型给的。只凭事件账就看得出一份留档是后台任务的、是被休眠停掉的，量具不用靠工具返回。

**证据。** `test_a_command_past_its_wait_moves_to_the_background_and_keeps_running`、`test_jobs_running_at_hibernation_are_kept_on_record_and_reported_after_waking`。

**改回去的代价。** 一个表达式，加上读它的地方。

### 8.3 “宿主不够时取一半”怎么读（006-12）

**问题。** 17 §6.5 写“受宿主实际资源约束：宿主不够时取一半，取了一半要照实写”。一半是谁的一半、哪几项，没有写。

**选项。**

- a. **逐项，取宿主实有的一半。** 要的核数比宿主的核数多，核数取宿主实有的一半；内存同理；进程数不收。宿主的数读不到就原样用。
- b. **逐项，取缺省值的一半**（2 核、4 GB）。
- c. **有一项不够就全部减半。**

**推荐 a。** 2 核 4 GB 的机器上是 1 核 2 GB，起得来，也给宿主自己留了一半。

**不选 a 会怎样。** 选 b：宿主比缺省值的一半还小时（2 核 3 GB），上限仍然超过宿主，内存上限形同没有，先倒下的是宿主。选 c：只是内存不够的机器白白少一半的核。

**兜住它的是什么。** 上限只会比设置层给的小，不会大。收过的项写在 `ensure` 的返回与 `status` 里，处境里照实写是 1e 的事。

**证据。** `test_limits_take_half_of_what_the_host_has_when_the_host_has_less`、`test_the_container_gets_the_fitted_limits_and_status_says_what_was_halved`。

**改回去的代价。** 一个十行的函数。

### 8.4 清扫的几个时间（006-12）

**问题。** 17 §6.2 的“关题后〔过一段宽限〕销毁”是占位；“题不存在”的环境什么时候清，没有写。

**定的。**

- 关题后 600 秒销毁（`env_close_grace_s`，组装层配置项，占位）。留这一段是让关题那一刻的收尾（交付时抓的环境清单、导出）先跑完。
- 账上没有这道题：本进程认识这个环境满 120 秒才清。刚起来的进程，账可能还没读完；也防着把数据目录指错的那一下把别人的环境清掉（数据标识不同时本来就不认，这是第二道）。
- 等人满 1800 秒休眠（`env_hibernate_s`，17 §6.2 定的 30 分钟）。
- “这道题现在怎样”答不出来的（查询出错、关题那条事件的时刻读不到），这一轮不碰。

**不这样会怎样。** 关题即删：收尾还在读环境时环境没了。题不存在即删：进程刚起来的那几秒里可能误删。

**证据。** `test_tend_clears_environments_of_closed_or_missing_tasks_only`、`test_tend_hibernates_only_what_has_waited_long_enough_and_is_not_in_use`、`test_task_state_answers_from_this_instances_books`、`test_a_closed_task_whose_closing_moment_cannot_be_read_is_left_alone`。

**改回去的代价。** 三个数。600 这个数请 cz 定。

### 8.5 进程重启后丢了采集的后台任务：标丢失，不杀（006-13）

**问题。** 17 §6.5 写“任务标为‘丢失’，照实告诉智能体，不假装它还在”。任务本身也许还在容器里跑着，杀不杀没有写。

**选项。**

- a. **不杀。** 标 `lost`，通知里写明：也许还在跑（用 `ps` 看），也许结束了；重启之后的输出没有留档，不能当依据。
- b. **认领时杀掉。**

**推荐 a。** 一个跑了几个小时的计算，结果多半写在工作区的文件里，输出流丢了不等于白跑。杀不杀让智能体自己定。

**不选 a 会怎样。** 选 b：执行层的进程每重启一次，所有任务里跑着的长计算全部作废。

**兜住它的是什么。** 留档的规矩没有松：丢了采集的那一段不登记，通知里写明不能当依据；它写进工作区的文件要当依据，仍然得用一条前台命令读出来，走正常的采集。

**证据。** `test_a_restarted_executor_adopts_environments_by_task`。

**改回去的代价。** 认领时多一条按记号杀进程的调用（现成的函数）。

### 8.6 不改规则、只是记下来的几处

- 一套数据的目录不再回来（删了、换了路径），它名下的环境没有人清，要人工清（`docker ps -a --filter label=paoding.realm`）。孤儿清扫故意不碰带题号的：属主进程死了正是任务级环境的常态。
- 这一份合入后产品里还没有任何一处在用任务级环境：适配层的接线在 1e。组装层已经建了这个对象，并把清扫钩子的第三段接上了，所以 1e 一接线，休眠与销毁就有人管。
- 出站仍是现有的闸门，休眠时拆、唤醒时重起。换成出口网关是 1c，届时顺序固定为先停环境再停网关、先起网关再起环境。
- 休眠着的环境仍然占着它的网络。容器服务缺省的地址池只够约 30 张网络，开着没关的题多了会建不出新的。1c 重做网络时改成休眠让出、唤醒重建；在那之前没有一处在用任务级环境。
- 容器里的身份、能力集、权限掩码、改属主都没有动，随 1d。
- 起不来时“系统在重试”目前是每来一条命令试一次；会话层面的退避随 1e。

## 九、实现时定下的细化（1c 的第一份：出口网关），等 cz 点头

写出口网关这一份时定下的。写法同第七、八节；都已照推荐的做法实现并有测试。1c 的另外几行（006-7、006-8、006-9，以及设置层的包源表）在下一份。

### 9.1 落点与这一份没做的（006-10）

**落点。** 表里写的是 `runtime.py`、`gate.py`、`compile.py`。实际：网关程序是新文件 `egress.py`；接它的改动在 `taskenv.py`（1b 加的任务级环境）；`compile.py` 只加档位与包源表两个字段。`runtime.py` 与 `gate.py` 没有改：按租约的沙箱（班次模型的题、判官、复核）照旧是每台授权主机一个闸门。并排的道理同 8.1。

**没做的三样，照实写：**

- **`host` 规则由网关承接。** 17 §7.2 写的是“`host` 规则由同一个网关承接，通路照宿主回环的设计”。宿主回环的通路那一份还没有合入 `main`，这一份里宿主在网关眼里一律不放行（规则里写了也不放行）。等那一份合入后单接。
- **设置层的包源表。** 执行层这一头做完了：`compile_spec(…, tier=, packages=)`，档位是 `declared` 时包源表不进规格。表放在设置里、设置页看得到改得了，在下一份。（补记：随 1c 的包源表一份做了，不碰体质：设置层 `scripts/settings_hub.py` 的 `net.packages`，缺即内置的那一张 `PACKAGE_SOURCES`，拒的地址与网关硬拒的同一张；`pd settings set net.packages`；设置页一节只在组装根打开 `Stack.packages_live` 时出现。适配层按档位把它交给 `compile_spec` 在 1e。）
- **适配层用它。** 同 1b：产品里还没有一处在用任务级环境，接线在 1e。

### 9.2 写名字的规则，名字解析到了私网地址：不放行（006-10）

**问题。** 授权范围里的规则写的是名字（`example.org:443`）。名字指到哪里由名字的主人定。它要是指到私网里（宿主在局域网里的地址、路由器、内网的别的机器），放不放？

**选项。**

- a. **不放行。** 网关答“拒绝”，记一笔“某名字（解析到私网地址）”，被拦的那句话里写得出来。要访问私网里的服务，规则里直接写地址（`192.168.1.20:8080`），人批的就是那个地址。包源表里的名字不受这一条管：表是部署的人维护的，可以指向内网镜像。本机题目容器的名字也不受管（它们是点名的容器）。
- b. 放行。人批了这个名字，它指到哪里都算。

**推荐 a。**

**不选 a 会怎样。** 选 b：一个公网上的名字，批的时候指着公网，之后改指 `192.168.x.x`，执行环境就连进了那台电脑所在的局域网。人批的时候看到的是名字，看不到它日后指向哪里。

**代价。** 内网里用名字的服务（公司内网的 `git.corp:443`）要写地址才开。二期公网缺省放行时这条照旧（私网仍然缺省拒）。

**证据。** `test_private_addresses_open_only_when_the_rule_writes_the_address_and_never_on_reserved_ports`。

**改回去的代价。** 小：网关里一处判断。

### 9.3 放行表里写了也不开的几样（006-10）

表里写的是“焚决的口、宿主的其他口、私网与链路本地地址缺省拒”。实现时“缺省拒”分成了两层，第二层是我加的：

- **缺省拒**（放行表里没有就不通）：一切。私网地址在规则里写明了就开（9.2）。
- **写了也不开**：宿主本身（它在网关接着的每张网络上的地址、缺省路由的下一跳、容器服务给宿主起的名字解析出的地址）；链路本地（云上的元数据服务在这一段）；到私网地址的保留端口（焚决自己的服务口：图服务、端点代理、工具端点，由组装层在服务起来之后告诉执行层）。

**为什么要第二层。** 第一层只挡得住“没批的”。授权范围里的规则可以来自会话的申请（人批），申请里写一个 `172.17.0.1:8000` 或宿主的局域网地址加焚决的口，卡上看着只是一个地址。宿主回环的设计里“保留端口硬拒”是同一个意思；这里把它落到网关的规则上，并且排在放行之前。

**不这样会怎样。** 批错一张卡，执行环境就够得到焚决自己的服务口（图服务、端点代理、工具端点）。这些口各有令牌把着，但执行环境本来就不该连得到它们。在桌面版容器服务上这一层尤其要紧：那里容器经 `host.docker.internal` 够得到宿主只监听回环的服务。

**证据。** `test_the_host_itself_is_never_reachable_even_when_a_rule_names_it`（宿主上监听全部接口的服务一个连接也没收到）、上一条的测试（保留端口）。

**局限。** 保留端口只对私网地址硬拒。宿主要是有一个公网地址，并且焚决监听在全部接口上，经那个公网地址的保留端口挡不住（焚决缺省只监听回环）。

### 9.4 只放 TCP；IPv6 全拒（006-10）

**选项。** a. 只放 TCP，UDP 与 ICMP 不通，IPv6 的出站全拒，问 IPv6 地址的答“没有”；b. 放行的“地址 . 端口”TCP 与 UDP 都开。

**推荐 a。** 包管理器、git、普通的网页访问都是 TCP。b 多开的是基于 UDP 的新式网页协议与各种隧道，名字解析也多一条绕开转发器的路。被拦的 UDP 照实告诉智能体：那句话里目的地带 `/udp`，并写明“这里只放行 TCP，申请也开不了”。

**证据。** `test_nothing_outside_the_table_is_reachable` 的 UDP 那一段。

**改回去的代价。** 小：规则里加一行，放行集合不用动。

### 9.5 访问摘要与“被出口拦下”的口径（006-10、006-14）

- **访问摘要 `touched`**：这条命令起步之后新建过的放行连接，记成 `net:<名字>:<端口>`。时刻由内核在连接新建的那一刻记下，“连一下就退出”的不会漏（1b 记下的闸门的那处老毛病，任务级环境这里没有了）。读出的时刻只会偏晚，偏的幅度是列一次集合的工夫，所以紧挨着的两条命令之间可能多记、不会漏记。
- **`egress_denied`**：命令退出码非零，并且它运行期间出口拦过连接或名字。两样都要：被拦了但命令自己处理掉了（退出码为零）不算环境的事；命令失败了但出口没拦过任何东西，不往出口上赖。回显末尾的那句话列出被拦的地址，至多六处。那句话只在回显里，不进留档。
- **记不到的**：命令运行期间网关没了，这一条的访问摘要取不到，记为空（出处的字段集合是内核定死的，没有地方写“不知道”）。那一条的结束方式本身是“环境没了”。

**证据。** `test_what_a_command_touched_is_what_the_gateway_saw_not_what_the_command_says`、`test_nothing_outside_the_table_is_reachable`。

### 9.6 网关的镜像（006-10）

网关要 python3 与 `nft` 两样。闸门用的通用镜像里没有 `nft`，所以网关有自己的镜像：`executor/src/paoding_executor/gateway.Dockerfile`（通用镜像加一个系统包；与网关程序放在一起，算体质路径上的文件），标签 `paoding-gateway:1`，部署机上先建一次：`docker build -t paoding-gateway:1 - < executor/src/paoding_executor/gateway.Dockerfile`。CI 里每次建。网关程序本身不烤进镜像，仍由执行层经 `python3 -c` 传入（与闸门同一个做法），改程序不用重建镜像。

**照实说的一处。** 云端这台机器够不到系统包源，建不了这个镜像。我本地跑测试用的是一个现成的、带这两样东西的镜像，打上了同一个标签；按构建文件建出来的那一个，是 CI 第一次跑的。

### 9.7 没有在这里核到的

- **真的公网。** 测试里的“外面”是一张容器网络，上面有我起的解析器、包源、表外站点。从真的公共包源装包、内容分发网络换地址，用的是与 `tests/verify16/` 核过的原型相同的机制，但这个实现本身没有对着公网跑过。要在够得到公网的机器上再核一次（接线之后的全栈测试里自然会走到）。
- **那台电脑（桌面版容器服务）。** 只在 Linux 的容器服务上跑过。那边宿主是一台虚拟机，`host.docker.internal` 解析得出地址，这个地址是否如预期进了“写了也不开”的名单，要在那边看一眼：`test_the_host_itself_is_never_reachable_even_when_a_rule_names_it`。

### 9.8 01 §3 的 T2 原文，这一份没有改

17 §18 写的是：T2 的那一句在出口网关落地的这一份里改，“契约的原文要与 `main` 上实际执行的一致”。这一份合入后，`main` 上实际执行的仍然是零出站：出口网关在仓库里了，但没有一处在用（接线在 1e），新的那一句里“每条连接留账”要到二期的访问账才成立。照“与实际执行的一致”这个理由，我没有在这一份里改，建议挪到接线的那一份。你要它现在改，我补一个提交。

### 9.9 不改规则、只是记下来的几处

- 8.6 记的两条在这一份里解决了：休眠着的环境不再占网络（休眠时让出、唤醒时重建）；休眠与唤醒的先后固定为先停执行容器再停网关、先起网关再起执行容器。
- 在跑的环境一个占一张网络，有本机容器之外的放行目标时再占一张。容器服务缺省的地址池约 30 张，同时在跑（不是休眠着）的环境因此有上限；部署给一张公用的出口网络（`TaskEnvs(wan=…)`）可以省掉第二张。组装层现在没有给。
- 每条命令结束时多问网关一次（约一百毫秒），取访问摘要与被拦的记录。
- 网关的记账留一小时：跑了一小时以上的命令，一小时前碰过、之后没再碰的地址不在它的访问摘要里。完整的访问账是二期（17 §7.5）。
- 本机题目容器现在是真的直连（网关把它接进环境的网络，只放行规则写明的端口），不再经闸门转发。“目标没在听，连接却成功”的那处老毛病（执行层已知缺口 3）在任务级环境里没有了。

## 十、实现时定下的细化（1c 的第二份：端口段与整台主机），等 cz 点头

写 006-8 这一份时定下的。写法同第七、八、九节；都已照推荐的做法实现并有测试。这一份叠在出口网关那一份（第九节）上。

### 10.1 落点（006-8）

表里写的是 `resources.py`（`RESOURCE_REQUESTABLE`）、`reducer/grants.py`、`compile.py`（`split_address`）。实际：

- **内核。** 两种形状登记在 `resources.py` 新加的 `RESOURCE_SPANS`，`RESOURCE_REQUESTABLE` 没有放宽（它仍然是“会话可以申请的形状”，只有 `主机:端口`）。收不收的判定在 `reducer/common.py`，三处用到：`problem.py`（开题）、`grants.py`（申请与批准）、`intent.py`（`needs_scope`）。卡上多两个可选字段，所以 `views.py`、`wire_schema.py`、`state.py` 各有几行。
- **执行层。** `compile.py` 加 `split_target`（三种形状）与 `compile_spec(..., spans=)`；`split_address` 没有动，缺省的编译结果与原来逐字段相同。放行在出口网关（`egress.py`），`taskenv.py` 把区间交给它。闸门那一套零行：它是逐个端口监听，开不了一段。

### 10.2 “人写的”是哪几处（006-8）

**问题。** 表里写“只接受来自人的（题面、扩权卡上人改写的）”。落到内核的操作上是哪几个？

**定下的。** 三处收，三处拒。

| 收 | 是什么 |
| --- | --- |
| `open_problem` 的 `scope` | 开题只有人的令牌能提交。题面里的地址怎么进 `scope` 是 006-7（下一份）；这一份只管进来之后收不收 |
| 人提交的 `request_scope` | 人在任务开着的时候自己加一条。照旧出卡、人批（见 10.5） |
| 人的 `grant_scope` 带 `patterns` | 会话申请了一个端口，人在卡上把它改宽（见 10.4） |

| 拒 | 回什么 |
| --- | --- |
| 会话的 `request_scope` | `schema_error`，“端口段与整台主机只能由人写：这里写明端口” |
| 图服务替 Intent 提的 `request_scope` | 同上 |
| `add_intent` 的 `needs_scope` | 同上。**连人写的 Intent 也拒**：随 `needs_scope` 的申请是图服务照抄、随审批一起批下的，不是人逐条看着写的；人要放宽有另外两条路 |

**不这样会怎样。** `needs_scope` 里的端口段原来不是被拒，是悄悄没了下文：Intent 加进去了，图服务替它提申请时形状不对被拒，这条 Intent 永远等着一份不存在的申请。现在在 `add_intent` 当场拒。

**证据。** `test_a_session_cannot_ask_for_a_span_or_a_whole_host`、`test_an_intent_cannot_carry_a_span_in_needs_scope`、`test_the_graph_cannot_file_or_widen_one_either`。

### 10.3 只在做完模型的题上收；形状开关缺省关（006-8）

**问题。** 端口段只有任务级环境的出口网关执行得了。班次模型的题（严格道、没开做完模型的开放道）用的是按租约的沙箱，逐个端口开闸门。这种题上人写了端口段怎么办？另外，适配层接上任务级环境是 1e，在那之前带 `exec_model` 的题也还跑在闸门上。

**选项。**

- a. **内核只在两样都成立时收**：题是做完模型的（开题时要抄入 `exec_model`），并且形状开关 `Config.scope_spans` 开着。开关缺省关，由组装根在 1e（适配层接上任务级环境、给它编规格时带 `spans=True`）打开，同时接到设置项上。不成立时开题就拒：开关关着回 `not_enabled`，不是做完模型的题回 `schema_error`。
- b. 内核一律收，执行层编不了的时候再报错。

**推荐 a。** 变更表三问里写的“形状开关可关”就是这个开关。

**不选 a 会怎样。** 选 b：人开题时写了 `主机:*`，题开出来了，第一次起沙箱时报“net 规则的 pattern 必须是 host:port”，人看到的是一道起不来的题。今天就是这样（内核开题时不查地址的形状）。

**这是一条新增的拒绝。** 班次模型的题上，`scope` 里写成这两种形状的，原来内核收下、起沙箱时报错；现在开题时拒。三种形状都不是的 `net` 地址（`not an address`、`*.example.com:80`、`h.example:99999`、行尾带换行的）审读后也改成开题时拒，见 10.10。

**这一份合入后的实际效果。** 组装层没有打开这个开关，所以产品里现在写这两种形状一律被拒（`not_enabled`），与出口网关还没有一处在用是一致的。

**证据。** `test_the_switch_must_be_on_and_the_task_must_run_to_completion`、`test_a_human_request_needs_the_switch_and_a_continuous_task_too`、`test_widening_needs_an_approval_the_switch_and_a_continuous_task`。

**改回去的代价。** 小：一个判断。

### 10.4 人在卡上改宽，改得了什么（006-8）

**定下的。** `grant_scope` 多一个可选字段 `patterns`：与申请的 `rules` 一一对应的地址列表，只在批准时给。每一条要么与申请的相同（不改），要么是**同一台主机**上、**盖住申请的那个口**的端口段或整台主机。

- 换主机不行，换成另一个端口也不行：那是另一条申请，不是把这一条改宽。
- 风险按改后的写法重查风险表，未命中按 r2，并且不低于申请时的；人照旧只可上调。表里只给 `q7.lab:8443` 标了 r0 的，改成 `q7.lab:*` 之后是 r2；人在表里给整台主机写了一行的照那一行。
- 申请记录的 `rules` 保持申请的原样，另记 `patterns`（批成了什么）；进 `Problem.scope` 的是改后的。事件体里两样都有，重放不读设置。
- 图服务的批准不能带 `patterns`。
- 卡的视图在可以改宽时带 `widen: true`（做完模型的题、开关开着、申请还在等、不随 Intent）；批过的带 `decision.patterns`。

**网页上的入口。** 这一份里只有接口（写操作与视图的字段）。卡片上的“改宽”在后面单独的一份网页改动里做了：只这个端口、一段端口、整台主机三选一，`web/SPEC.md`“运行时扩权”一节，测试 `web/tests/widen.test.tsx`。

**证据。** `test_on_the_card_the_human_widens_the_port_that_was_asked_for`、`test_only_some_rules_of_a_request_may_be_widened`、`test_widening_stays_on_the_same_host_and_covers_what_was_asked`、`test_the_risk_is_looked_up_again_for_what_it_was_widened_to_and_only_goes_up`、`test_patterns_left_as_asked_change_nothing_and_need_no_switch`。

### 10.5 盖一段端口的申请一律出卡（006-8）

人自己提的端口段申请，练习道白名单与只读白名单都不自动批，卡上写明原因（“盖一段端口，不自动批准”）。名单是按规则的字面逐条匹配的：名单里一行 `q*.lab:*` 的本意是“这些主机上写明的任何一个端口”，字面上却匹配得上 `q7.lab:8000-9000` 这条规则本身。不拦的话，人登记只读地址的名单会顺带自动批出整台主机。

**证据。** `test_a_human_may_ask_for_a_span_and_it_always_goes_to_a_card`。

### 10.6 已经盖着的端口不再出卡（006-8）

在用的端口段或整机通配盖着某个端口时，会话再申请这个端口，回 `schema_error`（“已在授权范围内（某某盖着）”），与申请一条已经持有的规则同一个回答。主机不分大小写，动作也要盖住。撤销之后不再盖着，照常申请。

不这样的话，人写了 `实例:*` 之后，会话每碰一个新端口仍然出一张卡，006-8 要解决的事等于没解决。

**证据。** `test_a_port_already_under_a_span_is_not_asked_for_again`。

### 10.7 网关怎么执行一段端口（006-8、006-10）

- **每一种区间一个只装地址的集合，加两条规则**，不把一段端口展开成一个个“地址 . 端口”（整台主机是六万多个）。换表时整个重排，与换表同一次原子提交。
- **排在硬拒之后。** 宿主本身、链路本地、到私网地址的保留端口，在端口段里与整台主机里照样不开。本机题目容器例外（与写明端口时相同：它是点名的容器，不是宿主）。写名字的规则解析到私网地址不放行（9.2）对端口段同样成立。
- **记账与放行分成各自的规则。** 写这一份时发现的：记账与放行原来写在同一条规则里，记账的集合满了（六万多项；放行了整台主机之后把它从头扫到尾就会满），那条规则就不算数，本该放行的连接被拒。现在记不上只是这一条不进访问摘要，连接照样放行。这一处对写明端口的规则也生效，是对第九节那一份的修正。
- **访问摘要里连着三个以上的端口并成一段**（`net:名字:低-高`），不然扫一遍整台主机，一条命令的出处里是几万行。
- **区间集合里名字解析出的地址带寿命，与写明端口的一样**：放行 6 小时，有流量就续。每个这种集合多一条规则“已建的连接、目的地在集合里、端口在这一段里 → 把集合里的这个地址续满，放行”；新建的连接照旧先记账再放行。名字换了地址之后，旧地址没人再用，6 小时后自己失效，不再留到规则被撤或网关重起。规则里写明地址的那种（`s_` 开头的集合）是人写的，不设寿命，留到规则被撤。（审读前这一条写的是“不设寿命”，理由是内核只对“地址 . 端口”集合续得了期；cz 审读时指出照写明端口的那一套做就行，改了，真环境里核过续得上，见 10.10。）
- **被拦的那句话里，旧地址写地址本身。** 名字最近一次解析里已经没有的地址，被拒时不再写成名字：写名字的话，读的人会以为名字不通。

**证据。** `test_a_port_span_and_a_whole_host_open_what_they_say_and_nothing_else`、`test_the_reserved_ports_stay_shut_inside_a_span_and_inside_a_whole_host`、`test_the_host_itself_is_never_reachable_even_when_a_rule_names_it`、`test_a_local_target_can_be_opened_over_a_span_too`、`test_a_rule_over_a_span_of_ports_gets_its_own_address_set_and_two_rules`、`test_ports_next_to_each_other_are_reported_as_one_span`；审读后补的两条真环境测试 `test_after_a_name_moves_its_old_address_shuts_once_its_time_is_up`、`test_a_full_accounting_set_does_not_stop_an_allowed_connection`（见 10.10）。

### 10.8 网关程序带版本号；版本对不上的环境重建（006-10、006-12）

**问题。** 网关程序是随网关容器的启动命令传进去的，容器在它就不变。执行层换了版本（比如这一份把放行表里的端口改成了区间），上一个版本留下的环境里跑着的还是旧程序，新的放行表它读不懂。

**选项。** a. 程序带版本号，执行层每次备环境时问一句；对不上就重建这个环境（工作区在，装进系统的东西没了，照 006-14 如实通知）。b. 新旧两种放行表都发，旧程序读旧的。c. 不管。

**推荐 a。** b 要永远背着旧写法；c 的结果是升级之后旧环境的出站全断，并且看不出原因。

**代价。** 以后每改一次网关程序并升版本号，升级后第一次用到的旧环境都要重建一次，智能体装进系统的东西要重装（工作区里的虚拟环境不受影响，那是 1d 的事）。所以版本号只在放行表的写法变了时升。

**现在的实际影响。** 没有：产品里还没有一处在用任务级环境。

**证据。** `test_a_gateway_left_by_another_version_of_the_program_is_rebuilt_not_spoken_to`（在跑的与休眠着的各一轮）。

### 10.9 还欠的，照实写

- **那台电脑的回环通配那一条证据。** 裁决里写的是“两样各一条，那台电脑的回环通配单独一条”。前两样有了。回环通配要等 `host` 资源进 `main`（宿主回环那一份）并由网关承接之后才有东西可测；现在宿主在网关眼里一律不通，把整台宿主写进规则也不通（有测试），但那是“一律不通”，不是“回环通配里的保留端口硬拒”。
- **体质试炼 T2 的做完模型一套。** 要全栈上真有任务级环境在跑，随 1e。
- **网页上的入口**：卡上的改宽在后面单独的一份网页改动里做了（见 10.4）。新建页上写端口段的那一行还没有，随题面里端口段的识别一起做（第十一节 11.10）。
- **Intent 的 `needs_scope` 里写错的地址。** 开题时三种形状都不是的地址现在拒了（10.10），`add_intent` 的 `needs_scope` 里没有加这一道：写错的照收，图服务替它提申请时形状不对被拒，这条 Intent 一直等着。与 10.2 里端口段原来的情形同类。这一处 cz 没有要，也是体质改动，没有顺手做；要的话是一行判断加一条测试。（补记：cz 2026-12-02 合 #216 时要了，接线那一份做了，16.10 第四条。）
- **风险表按规则的字面匹配。** 表里单给某个端口标了更高风险的，端口段盖到它时不随之升高。今天风险最高就是 r2，未命中的端口段本来就按 r2，所以只在“人给整台主机写了一行更低的风险，同时给其中一个端口写了更高的”这种表上才有出入；人在卡上可以上调。带 `exec_model` 的题上风险标注不决定开不开（006-9）。

### 10.10 审读后的改动（cz 2026-12-02）

10.1–10.6、10.8、10.9 照写的定下。改了的：

- **10.7 区间集合带寿命。** 照写明端口的那一套：名字解析出的地址放行 6 小时，有流量就续（规则见 10.7）。网关的启动参数多一个 `keep_s`（`TaskEnvs(keep_s=…)`），缺省 6 小时，只有测试给短的。真环境测试 `test_after_a_name_moves_its_old_address_shuts_once_its_time_is_up`（寿命给 6 秒）：在三倍寿命里每秒照地址连一次，一直通（续上了）；名字换了地址，旧地址在寿命里照样通，没人用之后到期不通，名字照样通、新地址在段里别的口照样放行。改之前跑这条，最后旧地址仍然连得上，红。
- **记账集合满了照样放行，补了真环境测试。** `test_a_full_accounting_set_does_not_stop_an_allowed_connection`：放行 `other.test:*` 与 `pkg.test:8080`，在执行环境里把 `other.test` 的 65535 个口各连一次（记账的集合装满，访问摘要是 `other.test:1-65535`），之后连 `pkg.test:8080` 照样通、只是不进访问摘要。把 `pass` 链改回“记账与放行写在同一条规则里”再跑这一条，最后一步被出口拦下，红（核过）。
- **开题时拒三种形状都不是的 `net` 地址**（体质，`reducer/common.py` 的 `shape_fault`，`problem.py` 一处）。原来开题不查，`not an address`、`*.example.com:80`、`h.example:99999`、行尾带换行的都照收，第一次起环境时才报错。现在 `schema_error`，理由写明三种写法与原文。班次模型与做完模型的题、开关开没开都一样拒。证据 `test_an_address_that_is_none_of_the_three_shapes_is_refused_at_open`（七种写法，各在三种设置、两种道上）。测试夹具里有一处开题写的是 `net` 的 `*`，改成了 `svc.test:443`。
- **会话申请的单个端口改整串匹配**（体质，`reducer/grants.py` 一处）。原来用 `re.match` 配 `$`，行尾带一个换行的 `主机:端口\n` 能过。证据 `test_a_session_request_must_match_the_whole_string`，改之前红。
- **`seen()` 读集合走一个可换的函数**（`egress.list_set`）。不在网关里跑的那三条测试换成替身，桌面上没有 `nft` 也跑得了。

## 十一、实现时定下的细化（1c 的第三份：题面里写明的地址开题即批，连同批了就开），等 cz 点头

写 006-7 与 006-9 这一份时定下的。写法同第七到十节；都已照推荐的做法实现并有测试。这一份叠在端口段那一份（第十节）上，只有后端：起草服务、内核、适配层、设置项。网页（新建页那一行、任务页那一栏、扩权卡上的改宽）另开一份。

### 11.1 落点（006-7、006-9）

表里写的是 `qicao/…/vet.py`、`graph/…/reducer/problem.py`、`state.py`、`views.py`。实际：

- **起草服务。** 那张表（原文里字面出现的每个地址、在哪一句、默认进不进）在新文件 `qicao/…/stated.py`，确定性，不调模型；`vet.py` 照它写规则与出处账；`service.py` 收人的勾选、把表带给新建页（回车之前的前置抽取也带，见 11.3 末）；`extract.py` 多一个函数认代码区间里的地址；`policy.py` 读设置项；`draft.py` 多一个角色。
- **内核。** 来源字段的解析在 `reducer/common.py` 的 `_rule`，`problem.py` 只有一行（开题时收）。`views.py` 没有改：任务视图本来就把规则原样带出，多出来的字段跟着出来（有测试钉住）。`state.py`、`wire_schema.py` 是类型。
- **批了就开（006-9）。** 在适配层 `tools.py` 的 `solve_reach`（原来叫 `solve_ceiling`，现在除了上限还回答“标 r2 的编不编”，所以改了名），`session.py` 与工具里各一处调用。`compile_spec` 没有改，同表里写的。

### 11.2 哪些题上生效（006-7）

**问题。** 表里写“题面里字面出现的服务地址，开题时进 `Problem.scope`”，没有写是哪些题。

**做法。** 四个条件都成立才生效：运行时扩权开着（`grants.runtime`）；执行模型是做完模型（`lanes.exec_model = continuous`）；这道题会进开放道；回滚开关 `grants.statement` 没有关（设置里没写这一项即开）。此外组装根要放行（11.9；产品里这一份还没有放行）。判定道、人工验收、班次模型的题上，`vet` 的输出与这一份之前逐字相同。

**为什么只在做完模型的题上。** 006-9（批了就开）只对带 `exec_model` 的题成立，而题面地址在风险表里多半没有登记、标的是 r2。放在班次模型的题上，规则进了授权范围，求解会话却编不进去：人在任务页看到“开题时即可访问”，环境里实际不通。这正是这次要拆的那堵墙，不能再砌一遍。做完模型今天只在开放道上，所以条件里也写了开放道。

**不这样会怎样。** 判定道的题多一种开题即批：练习道的信封要逐条对规则，题面地址进了范围会把本来够格零确认的题挤出练习道；评测题的同条件（17 §15.3）也要重核。这些都不在一期裁定的范围里。

**从平台导入的题。** 裁决里写“从平台导入的题也一样”，说的是任务页那一栏。内核一侧已经一样：任何题的开题体带了来源，视图都原样带出。但导入的题今天是判定道、班次模型，起草服务不给它写来源，所以没有可列的。等判定权在平台的题也走做完模型时，导入确认处那一行随之接上。

**证据。** `test_switched_off_the_output_is_what_it_was`（三种关法各一轮，与之前逐字相同）、`test_judged_tasks_are_untouched`、`test_settings_doc_reads_the_switch`、`test_any_task_may_carry_it_and_shift_tasks_run_as_before`（内核）。

### 11.3 默认进的是哪些：题面里字面出现的都进，模型的指认不用来放行（006-7）

**问题。** 设计写“起草可用时，沿用现有的做法：模型只指认原文区间，`vet()` 逐段字面核对”。现有的做法里，只有模型指认为“入口”的地址才算数；指认为“参考资料”的、模型漏掉没指认的，只当文字。照搬过来，一个题面里写得清清楚楚的服务，会因为起草把它标成参考、或者干脆漏了，开题后还是不通。同时证据行要求“起草不可用时按形状识别的结果相同”，而按形状识别时没有“入口”与“参考”之分。

**选项。**

- a. **题面里字面出现的地址默认都进；模型的指认只用来多认出引用材料。** 起草标为入口、标为参考、没有指认的，一律默认进。只有两种默认不进：引用材料里的（11.4），那台电脑上的（11.5）。
- b. **只有起草指认为入口的才进。** 参考与漏指的不进；按原话直开时没有指认，就全部进。

**推荐 a。** 批准的依据是“人把地址写进题面并开题”，不是模型怎么看这个地址。模型在这里只能把东西往外拿（标成引用材料），拿不进来：它写不出原文里没有的地址，也不能让一个本来不进的地址进来。两条路的结果因此相同：起草没有标任何引用时，表与规则同按原话直开的逐条一致。

**不选 a 会怎样。** 选 b：同一段题面，起草可用时比不可用时开得少，并且少在哪里取决于模型这一次怎么标；“参考 https://… 上的文档”这种地址开题后不通，智能体还得逐个申请，而人明明写了。

**a 的代价，照实写。** 引用材料如果没有任何形状上的记号（没有引号、不在引用行、不在代码里），起草又没有标出来，它就默认进。兜住它的三样都在：新建页回车前逐条列出、可以去掉；开题后任务页固定列出，当场可撤；按原话直开与经接口开题时没有人看新建页，这种情况下只剩后两样。

**人的勾选按地址认，表过态的照人的。** 设计要新建页回车之前就列出那一行、每条可勾，开放道不出确认卡，所以勾选发生在起草之前。回车之前的表由前置抽取带出（不调模型，只有机械的那一道）；回车之后起草可能把其中一个地址认成引用材料。人在那一行里看到它是勾着的并按了回车，它就进，来源里带 `picked`；人没有表态的（经接口开题、按原话直开）照默认。勾选的键是地址本身，不是表里的下标：两张表里同一个地址取的出处可能不是同一处。地址不在题面里的勾选被拒。这道题最后不走开题即批（有判据、人工验收）时，回车之前的勾选不作数，不报错：那时还不知道这道题进哪条道。

**证据。** `test_an_address_the_draft_did_not_point_at_is_still_the_persons`、`test_a_drafted_quoted_span_is_off_by_default_and_everything_else_is_on`、`test_raw_and_drafted_agree_when_the_draft_marks_nothing`、`test_property_every_rule_is_literally_in_the_statement`、`test_a_pick_made_before_drafting_holds_when_the_draft_then_marks_it_quoted`、`test_the_extract_view_lists_the_table_before_enter`。

### 11.4 怎么认引用材料（006-7）

裁决写的是：起草可用时按起草指认的区间，按形状识别时按地址所在的句子是否在引号或代码块里。落成两道，**哪一道认了都算，并且机械的那一道在起草可用时也查**（起草把引号里的地址标成了入口，照样默认不进）：

| 认法 | 表里的原因 | 说明 |
| --- | --- | --- |
| 起草把这个区间指认为引用材料 | `quoted` | 起草提示里多一个角色，见 11.7 |
| 地址所在的行是引用行（以 `>` 开头） | `quote` | |
| 地址在一对引号里，引号里还有别的内容 | `quote` | 认四种成对的引号；不跨行；直引号成对出现才算 |
| 地址在代码块里 | `code` | 抽取时整段代码是一个区间，里面的地址另认一遍 |
| 地址与别的内容写在同一段行内代码里 | `code` | 例如一段报错、一行输出；一条连这个地址的命令不算（第二十节） |

两种写法不算引用材料：**引号里只有这一个地址的**（那是在强调它，不是在引用别人的话），**行内代码里只有这一个地址的**（反引号只是排版）。后一种当普通地址，所以也过上面两道：它在引用行里、在一对还有别的话的引号里，算 `quote`（判“引号里只有它”时连反引号一起看，“`` `主机:端口` ``”仍是强调）；起草把这个行内代码区间指认为引用材料的，算 `quoted`（审读后补的，见 11.11）。

同一个地址在题面里出现几次只上表一次：有默认进的那一次就取它，否则取最先的一次。

**为什么按“引号里的一段”而不是按“句子”。** 裁决的字面是“地址所在的句子在引号里”。抽取切出来的句子以句读为界，一句话里常常是正文带着一段引语（“同事发来的报错：‘连接某地址超时’，另外去某地址看看”）。按整句算，要么把正文里的地址也算成引用，要么把引语里的算成正文。所以取更小的单位：地址是不是落在一对引号之内。

**证据。** `test_in_quote`（九种写法）、`test_the_table_lists_every_literal_address_with_its_default`、`test_inline_code_with_more_than_the_address_is_quoted_material`、`test_the_same_address_twice_is_listed_once_preferring_the_plain_mention`、`test_the_mechanical_check_still_runs_when_drafting_works`；行内代码里只有地址的三条：`test_inline_code_with_only_the_address_on_a_quote_line_is_still_quoted_material`、`test_inline_code_with_only_the_address_inside_quotes_is_still_quoted_material`、`test_inline_code_with_only_the_address_can_be_marked_quoted_by_the_draft`。

### 11.5 那台电脑上的地址：上表，这一版不能进（006-7）

表里写“那台电脑的回环地址为 `host`”。`host` 资源随宿主回环那一份（#184），还没有进 `main`；出口网关今天对宿主一律不通（第九节 9.3），把回环地址登记成 `net` 规则是一条写了也不通的规则。

**做法。** 回环地址（`localhost`、`127.x.x.x`、`0.0.0.0`、容器引擎给宿主起的那两个名字）照样上表，标“那台电脑上的地址，这一版不能开题即批”，默认不进，人也勾不上（勾了回 400）。`host` 资源进来、网关承接之后，这里改成登记 `host` 规则，表的形状不变。

**保留端口那一条证据因此还欠着。** 焚决自己的保留服务口都在那台电脑上，这一版那台电脑上的地址一律不进，所以“题面里写了保留端口也不开”眼下是“一律不开”里的一种，不是单独的一条判定。别的机器上碰巧同号的端口不是焚决的口；到私网地址的保留端口由出口网关硬拒（9.3，有测试）。

**证据。** `test_loopback`、`test_the_table_lists_every_literal_address_with_its_default`、`test_bad_picks_are_refused`。

### 11.6 来源字段的形状（006-7）

`from: {start, end, sentence, picked?}`。

- `start`、`end` 是题面文本里的**码位**区间（左闭右开），`sentence` 是第几句（从 1 起，按抽取的切法）。题面文本就是开题时登记的那份题面留档，区间是对着它数的。落进事件日志的用码位，与读端用什么语言无关；起草服务给新建页的那张表里是 UTF-16 下标（与它给的其余区间一致，前端字符串直接切）。
- `picked` 只在为真时给：这条默认不进（引用材料里的），是人在新建页勾上的。
- 内核把三个数查严（整数、`0 ≤ start < end`、`sentence ≥ 1`、不许多余的键），**不收整数值的字符串**。内核别处的整数字段历来也收字符串；这是新字段，没有旧数据要照顾。
- 内核**只存不解释**：不核对区间是不是真的落在题面里（内核不读留档的内容），不进画像、等级与消费门。它是给人看的记录。所以班次模型的题、判定道的题带了也收，尽管起草服务今天只在 11.2 的题上写它。
- 只有开题时写下的规则可以带。申请的规则里给了即拒；随 Intent 的 `needs_scope` 里给了不留。

**证据。** `graph/tests/test_scope_from.py` 全部；起草服务一侧 `test_service_returns_the_table_in_utf16_and_the_batch_in_code_points`。

### 11.7 起草提示只在生效的部署上多一个角色（006-7）

**问题。** 让起草标引用材料，要在起草提示里加一个角色。起草提示在体质路径上，改了它，所有部署的起草都跟着变，包括这项功能根本不生效的。

**做法。** 提示里的 `quoted` 角色与那一句说明，只在当前设置下这项功能生效时才有（每次起草时问一次设置，设置改了下一次起草就跟上）。不生效时提示与以前逐字相同。草案的解析一直收这个角色；功能不生效而草案里给了它，按参考资料处理。行内代码里只写了一个地址的，抽取时不单列地址区间，所以 `quoted` 这个角色也可以指向代码区间（只这一个角色可以；代码区间标 `entry`、`reference` 照旧是不合格的草案），提示里多一句说明，同样只在生效时有（审读后补的，11.11）。

**不这样会怎样。** 不生效的部署上，模型多了一个可选的标法，原来会标成入口的地址有一部分会被标成引用材料，开题零出站下它们从“高亮并注明执行时可申请”变成“只当文字”。影响不大，但那是一个没有人要的行为变化。

**证据。** `test_the_prompt_mentions_quoted_only_when_asked`、`test_the_model_drafter_asks_each_time_whether_to_mark_quoted_material`、`test_quoted_role_is_plain_reference_where_the_feature_does_not_apply`。

### 11.8 批了就开（006-9）

- **哪些会话。** 做完模型的题上的求解会话与复核会话：编入授权范围里没撤销的全部规则，不看风险标注（组装根放行之后，11.9）。服务于某条 Intent 的会话照旧取那条 Intent 的风险（做完模型的开放道题上没有这种会话）；bootstrap 照旧 r0；班次模型的题一律照旧。
- **“人批过的”为什么可以读成“范围里没撤销的全部”。** 做完模型的开放道题上，规则只有三种来路：题面里写明的（开题是人的令牌）；扩权卡上人批的；人登记的只读白名单命中、图服务自动批的（风险表给 r2 的不自动批，所以自动批下来的不高于 r1，本来就编得进）。练习道白名单只认练习道开的题，不作用于开放道。三种都出自人。
- **风险标注仍然查、仍然进账**，卡上照旧显示，用途是记录。题面地址在风险表里没命中的，出处账里注“按规格缺省 r2（只作记录）”。
- **表里写的体质一侧那一处没有做**：“宿主回环第一步给扩权卡加的‘人标 r1 或 r2’，在带 `exec_model` 的题上不再决定开不开”。那个字段随 #184，`main` 上还没有。#184 合入后，它在做完模型的题上自然不再决定开不开（会话上限已经是 r2 并且编入），到时只需在那份设计的原文里改一句，并把卡上的说明改掉。17 §18 写的“宿主回环设计原文在落地 006-9 的那一份里一并改”也因为同样的原因做不了：那份设计还没有进仓库。

**证据。** 见第三节 006-9 一行。

### 11.9 这一份合入后产品里还不生效：两处由组装根放行（006-7、006-9）

**问题。** 写完自查时发现的。产品里做完模型的题今天仍然跑在按租约的沙箱里（适配层接任务级环境在 1e）。那种沙箱的出站走闸门，闸门只连得上本机的题目容器；规格里编进一个别的目标，沙箱直接起不来，会话按失败释放。题面地址开题即批会在开题时就写下这样的规则，批了就开会把人批过的、标 r2 的规则也编进去。设置里已经把执行模型指到做完模型的部署上，这一份合入后题面里只要写了一个外面的地址，求解会话就一个也起不来，比合入之前更糟。

**做法。** 两样各加一道由组装根给的放行，缺省关，产品的组装根这一份里不打开：

- 起草服务一侧：组装根里的起草服务（`scripts/kaiti_hub.py`）在没放行时把“题面地址开题即批”按关处理，设置项怎么写都一样。放行之后才轮到设置项 `grants.statement` 说话。本机的 `pd kaiti` 同样先按关。
- 适配层一侧：`AdapterConfig.approved_open`。关着时求解与复核会话的上限照旧（r1，标 r2 的不编）。

两处都在 1e 把做完模型的题接到任务级环境（出口网关）时打开，与端口段的形状开关（10.3）同一份。**所以这一份合入后，对现在跑着的任何一道题没有影响**（有测试：全栈上做完模型开着、组装根没放行时，没有那张表，授权范围只有工作区）。

**不这样会怎样。** 见“问题”。另一个办法是让按租约的沙箱遇到连不上的目标时跳过它照常起：那要改闸门那一套（体质路径），而那一套在做完模型的题上本来就要退役。

**证据。** `tests/integration/test_settings_keys.py::test_pd_turns_stated_addresses_off_and_the_draft_service_follows`（前半段：没放行时没有那张表）、`tests/integration/test_stated_grants_e2e.py::test_until_the_assembly_root_opens_it_approved_r2_rules_stay_out`、`adapter/tests/test_request_access.py::test_approved_open_is_off_unless_the_assembly_root_turns_it_on`。

### 11.10 还欠的，照实写

- **网页。** 新建页输入框下方那一行（按句逐条列、每条可勾）、任务页结构页顶部“开题时即可访问”（可当场撤销）、设置页上的开关，在后面单独的一份里做了（不碰体质；`web/SPEC.md`“原文里写明的地址”一节，测试 `web/tests/stated.test.tsx`）。界面上照网页的用词表写成“新建后直接可以访问”“新建时即可访问”“原文第 n 句”。扩权卡上的改宽（006-8 的网页一侧）在再后面的一份里（`web/tests/widen.test.tsx`）。
- **题面里写端口段或整台主机。** 设计写“人可以在题面或新建页写端口段或整台主机”。抽取今天只认 `主机:端口` 与网址；题面里写了端口段的，认出来的是它的第一个端口。端口段的形状开关缺省关着（第十节 10.3），随适配层接线（1e）打开，题面里的识别与新建页上改宽那一行一起做。
- **`pd kaiti`** 这条路先关着（11.9），也还没有勾选的参数；打开时一并加。
- **打开组装根的两道放行**（11.9）：随 1e。
- **真容器里“连得通”的端到端。** 这一份的全栈测试用的是执行层的进程内替身，看的是编给执行环境的规格。出口网关按规格放行有真容器测试（第九、十节）。两头接起来要等适配层接上任务级环境（1e），T2 试炼的做完模型一套也在那里。
- **保留端口、回环地址**：见 11.5。
- **从平台导入确认处的那一行**：见 11.2。
- **这台电脑在局域网里的地址**（cz 审读时记下，这一份不改）。题面里写的是这台电脑在局域网里的地址（`192.168.x.x` 这类，不是回环的那几种写法）时，它上表、能勾、默认进，但出口网关到宿主一律不通（9.3：宿主在这个命名空间里的各个地址硬拒），任务页却写着“新建时即可访问”。起草服务认不出一个私网地址是不是宿主本身。等整台电脑那一种资源（`host`）进来、出口承接之后一并处理：那时这台电脑的地址登记成 `host` 规则，表上标法与回环的相同。

### 11.11 审读后的改动（cz 2026-12-02）

11.2、11.3、11.5–11.9 照写的定下；11.4 同意，补了一处漏掉的：

- **行内代码里只有这一个地址的，也过引用行与引号那一道、也看起草的指认**（体质，`qicao/…/stated.py` 与 `draft.py`）。原来代码区间那段循环里，行内代码里只有这一个地址的直接当普通地址，两道都没过：引用行里、引号里的地址包一层反引号，默认就从“不进”变成了“进”。现在它当普通地址，照样过两道。起草要标它，指认的是那个代码区间，草案解析为此让 `quoted` 角色可以指向代码区间，起草提示在生效时多一句。证据见 11.4 的三条，改之前三条都红（核过）。
- **11.10 记下局域网地址那一条**，不改代码。

## 十二、实现时定下的细化（1d 的第一份：执行环境里装包），等 cz 点头

写 006-11 这一份时定下的。写法同第七到十一节；都已照推荐的做法实现并有测试。能力完整的镜像 `full`（装哪些库是数据）另开一份。

### 12.1 落点（006-11）

表里写的是 `runtime.py`（`_launch_steps`）。实际在 `taskenv.py`：身份与能力只给任务级环境，按租约的沙箱（班次模型的题、判定器、复核）照旧能力全丢。并排的道理同 8.1。

### 12.2 改回给谁：工作区目录的属主（006-11）

“会话后端的那个用户”取工作区目录自己的属主（适配层建的目录）。不另设配置项：会话后端与工作区本来就是同一个用户，取目录的属主不会错，也不会因为配置写错而把文件改给别人。工作区目录的属主是管理员（整套系统以管理员身份跑）时不改，两边本来就是同一个身份。

### 12.3 “不随文件总数涨”做到哪一步（006-11）

改属主只改这条命令期间状态改变过的（往前留一秒，免得同一秒里的漏掉），这一半做到了。但要找出它们，`find` 仍要走一遍工作区、看每个文件的状态改变时间：走这一遍随文件总数涨，只是很便宜。云端 Linux 上两万个文件的工作区，这一步约 0.1 秒（`test_the_ownership_step_walks_but_does_not_rewrite_a_big_workspace` 每次跑时打出读数）。不走一遍的办法是在容器里监听文件变动，要多一个常驻的进程、还有监听数的上限，这一份没有做。**定下（cz 2026-12-02）：** 走一遍工作区可以，不做常驻盯着文件变动的进程；工作区到了要走几十秒的那种规模再议。

### 12.4 虚拟环境怎么建（006-11）

- `--system-site-packages`：看得见镜像里装好的库（能力完整的镜像把常用库装在系统里），pip 装的另落在虚拟环境里。不这样的话，`PATH` 先找虚拟环境之后镜像里的库就看不见了。
- 镜像的 python 带 pip 时不在虚拟环境里另装一份 pip：建一个只要几十毫秒，另装要两三秒（每个环境第一次建起来时花一次）。`bin` 里放 `pip`、`pip3` 两个小脚本，转到虚拟环境的 `python -m pip`，装的东西照样落在虚拟环境里（有测试看落点）。
- 已经有了（重建、唤醒、换届）不动它。镜像里没有 python3 时不建，命令照常能跑。

### 12.5 撤回办法的粒度（006-11）

表里写“按题或按部署关掉，退回只许 pip”。这一份只做了按部署：`TaskEnvs(system_packages=False)`，组装层的配置项随 1e。按题关要在开题事件里多一个字段，进内核，这一份没有做。**定下（cz 2026-12-02）：** 按部署够了，不做按题。

### 12.6 环境清单里装了什么（17 §6.6）

`status` 多三样：身份、虚拟环境的位置、装了什么（虚拟环境里 pip 装的，系统里相对建环境时多装的）。“相对镜像多装的”取的是环境建起来那一刻的系统包清单，记在容器里，所以重建之后从零算。环境停着时不为了查它把环境叫醒，这一栏是空的。交付时自动抓一份登记成留档（17 §6.6 的第二条）在适配层，随 1e。

### 12.7 能力完整的镜像 full（不碰体质，另一份）

17 §6.3 的缺省基础镜像在 `scripts/images/full/`：`Dockerfile` 加两份清单（`apt.txt` 系统包、`pip.txt` 装进系统 python 的库），一行一个，改清单不改构建文件。几处定法：

- **清单是首版〔占位〕。** 编译与构建、取文件、命令行常用、网络排查（只连只查，执行环境改不了网络）、密码学与数论的库（含头文件）、数值、约束求解、网络与协议、解析。清单等 cz 定，在那之前照占位的（cz 2026-12-02）。
- **不钉版本。** 建镜像时实际装上的版本写进镜像里的 `/etc/paoding/full/manifest.txt`；镜像的摘要定了这一版。钉版本要人跟着升，清单是数据，跟得上的是镜像摘要。cz 2026-12-02 同意。
- **基础镜像** `python:3.12-slim-trixie`（带 pip；执行层的虚拟环境用镜像里的 pip，12.4）。审读前是 bookworm，cz 在 ARM64 的电脑上建不出来：z3-solver 近来的版本在 ARM64 上只有要 glibc 2.38 的轮子，bookworm 的 glibc 是 2.36，pip 退回从源码编译、编不出。换成 trixie（glibc 2.41）后 cz 那边 66 秒建成、1.39 GB，库全装上。随之 `apt.txt` 里的 `dnsutils` 改成 `bind9-dnsutils`：trixie 里前者只是过渡用的名字，装上之后查回来是“没装”，镜像测试有两条红在这里。
- **CI 里单独一个流程建它**（`.github/workflows/image-full.yml`，清单、执行环境或这个测试改了才跑），**x86 与 ARM64 两种运行器上各建一遍、各验一遍**（审读后加的：某种架构上没有现成轮子的库，在 CI 里就红，不用等那台电脑），在任务级环境里验：清单里每个库从工作区的虚拟环境里 import 得到、每个系统包装着、清单写进了镜像、编得了跑得了一个 C 程序、pip 装的落在工作区不动镜像（`tests/integration/test_image_full.py`）。那里镜像不在即失败；平时的 ci 里没有建，跳过。云端这台够不到系统包源，镜像是 CI 第一次建的。
- **登记与进事件。** 组装配置里登记成基础规格名 `full`（`executor.bases.full`），做完模型的题缺省用它、`env.baseline_ref` 带上镜像摘要，都随 1e。（后来单独一份，见第十七节。）

### 12.8 还欠的，照实写

- **用户命名空间映射。** 17 §6.4 建议 Linux 上开，使容器里的管理员不是宿主的管理员。这是容器服务的配置，不在执行层；部署说明随 1e 的组装层一起写。测试环境没有开。
- **macOS 上的属主。** 桌面版的容器引擎把绑定挂载的属主拉平成挂载目录的属主（cz 的电脑上读到 501:20），改属主这一步在那里多半什么也不改。cz 在那台电脑上跑了这一组：12 条里 11 条过，`test_only_what_changed_during_the_command_is_given_back` 不过，原因是“老文件仍是管理员的”这个前提在那里摆不出来（管理员建的文件这边看就是挂载目录的属主）。审读后改成：这条测试先看管理员建的文件这边读到的属主，不是 0:0 就跳过并写明读到了什么；Linux 上的引擎不拉平，照真测，CI 不许跳过。
- **体质试炼 T2 的做完模型一套**：随 1e。

### 12.9 审读后的改动（cz 2026-12-02）

12.1、12.2、12.4、12.6 照写的定下；12.3、12.5 定下了，见各条。装包那一份改了的只有一处测试：`test_only_what_changed_during_the_command_is_given_back` 在属主拉平的引擎上跳过并写明读到的属主（12.8），不碰执行层的代码。镜像那一份（12.7）：缺省底换成 trixie、`dnsutils` 改成 `bind9-dnsutils`，建镜像的流程在 x86 与 ARM64 两种运行器上各跑一遍；清单照占位、不钉版本，cz 同意。
## 十三、实现时定下的细化（1e 的第一份：求解会话接上任务级环境），等 cz 点头

这一份不碰体质：改的是适配层与功法 H3。合入后产品里还不生效，组装根没有把任务级环境交给适配层（13.7）。

### 13.1 落点

- 适配层 `AdapterConfig` 多三项：`task_envs`（任务级环境，缺省不给）、`packages`（读设置层包源表的函数）、`env_limits`（缺省执行层的 `TASK_LIMITS`）。
- 会话运行器：哪些会话用它（13.2）、工作区按题（13.3）、派工时 `ensure`（13.4）、热对齐走 `ensure`、会话结束与叫停不拆环境。
- 工具宿主：`exec` 转到这道题的环境，`jobs`、`env`、`ask_human` 三个新工具，执行层的通知随任意工具的返回带出。
- 功法：`h3.base@3`（本火修订，不升品阶）：工具面的顺序加三样，参数多一项 `continuous`（任务级环境上的会话多给哪几样工具）。功法存档照规矩补了。静态验体那张“工具用什么事件”的表（`shapes.TOOL_EVENTS`）还没有这三样：它是量具，不能与被量的改动同一份，单独一份补（`ask_human` 用 `ask`，另两样不经会话令牌）；这一份里三样工具由代码按 `continuous` 加上，不写进会话形态，静态验体用不到它，第二份的形态要写进去之前先合那一份。

### 13.2 哪些会话用它：三样同时成立

接了任务级环境、题是做完模型、席位是求解，**并且这道题开题时的那一版功法的 H3 写了 `continuous`**。第三样是我加的：开在 `h3.base@2` 那一版功法下的做完模型的题，打开开关之后照旧按租约起容器跑完，工具面与提示词都是开题时那一版的（FJ6 的“在跑的题不受升级影响”）。代价是开关打开那一刻在跑的做完模型的题拿不到任务级环境，要关了重开。**定下（cz 2026-12-02）：** 照这样，可以接受。

复核会话照旧：在副本上、自己的按租约容器里。

### 13.3 工作区按题，会话目录里放一个符号链接

工作区在 `<root>/tasks/<题号>/workspace`。每个会话仍有自己的会话目录（会话文件、记录、模型容器的 HOME），里面的 `workspace` 是指向题的工作区的符号链接。这样模型容器的启动器、会话记录、失败原因的落点一处都不用改；容器服务挂载时跟着链接走。换会话不拷（独行形态的接力在这里不做），第二个会话看见的就是第一个会话写下的。

**一处随之变了的**：复核会话拷的是“交出这次交付的那个求解会话的工作区”，现在这个目录就是题的工作区，所以**复核拷的是开始复核那一刻的工作区**。

审读前这里写的是“交付之后、复核开始之前求解会话又改了文件，复核看到的是改过的”，请 cz 在“一期接受并写明”与“交付时打快照”之间定。cz 没有照“一期接受”：任务级环境不归会话，会话交付、结束了，环境里的后台任务还在跑、还在改工作区，复核拷到的是改到一半的。**定下（cz 2026-12-02）并已实现：** 交付成功时，先停掉这道题环境里还在跑的后台任务（它们到停下为止的输出照常登记成留档，停掉不丢证据），交付的返回里告诉智能体停了几个（`jobs_stopped`，停了的话 `detail` 里多一句）。交付之后，**只有人的追问会再改它**。停不了的（环境不在、问不到）不影响交付。（下一份里交付后的环境清单排在停掉之后，见 14.7。）

**证据。** `test_a_successful_delivery_stops_what_is_still_running_in_the_background`（替身：在跑的停、跑完的不动、交付被拒的不停）、`test_a_delivery_with_nothing_running_says_none_were_stopped`、`test_delivering_stops_a_background_job_before_it_changes_the_workspace`（真容器：后台命令原定交付之后写文件，交付时被停，文件没有出现，它的输出有留档）。

### 13.4 每次派工 ensure 一次

求解会话开始时按这道题此刻的授权范围编规格，交给 `ensure`：不在了就建，休眠了就唤醒，上一个进程留下的就认领，被外面删了就重建，在跑就把闸门对齐到规格。规格：批了就开（求解会话编入没撤销的全部规则）、档位“包源”加设置层的包源表、端口段照编、资源上限取 `env_limits`。

起不来（容器服务没应答、磁盘满、授权编不了）：会话不起 CLI，按失败释放，原因写“执行环境起不来：…”。退避由司南做（17 §4.3 第 4 条，`h2.sinan@3`），随 1e 的第三份。

会话在跑时环境被删了：命令里执行层当场重建，这条命令不执行，智能体读到那句人话与原因码 `env_rebuilt`（1b 的做法），会话照常往下走。

### 13.5 工具的形状

- `exec`：收 `cmd`、`wait_s`（1 到 600，缺省 120）、`background`、`cwd`。**不收旧的 `timeout_s`**：这个名字的意思是“到时杀掉”，在这里不成立，收下来改名只会让人以为还会杀。返回在原有四样之外，非正常结束时带 `ended_by`，环境类的失败带 `reason`，转后台时带 `job`。
- `jobs`：`list`、`tail`、`wait`、`stop`。没有的任务号回 `unknown_ref`。
- `env`：`status`、`rebuild`。执行层的环境标识不给智能体（对它没用）。
- `ask_human`：字段与内核的 `ask` 一一对应，凭据先遮掉。返回里说清下一步：`wait` 为真是“这次会话可以结束，答复之后接着做”，否则是“接着做别的”。
- `show` 的区间放宽到 64 KB（17 §6.5）。
- 班次模型的会话、复核会话的工具形状逐字节不变（零差迁移的常驻回归照旧过，另有一条测试直接比）。

### 13.6 执行层的通知随任意一个工具带出

后台任务跑完、休眠时停了哪些任务、重启丢了哪些任务的采集：执行层攒着，适配层在每一次工具调用之后取走，挂在这次返回的 `notices` 里，取走即清，所以只带一次。

### 13.7 这一份合入后还不生效

组装根没有把任务级环境交给适配层（`task_envs` 缺省空），做完模型的题照旧跑在按租约的沙箱上。接线、打开前面几份留着的放行（端口段的形状开关、题面地址开题即批、批了就开、设置页的包源表）、`executor.bases.full` 的登记与镜像摘要，和求解会话的新形态（`h1.solo@3`：提示词、处境同源、原地续接、没有轮数上限）放在 1e 的第二份，一起打开。分开是因为功法存档只增不改：工具面先定下来，形态那一版的提示词能照着已经合入的工具写。

### 13.8 还欠的，照实写

- 交付时自动抓一份环境清单登记成留档（17 §6.6 第二条）：随第二份（它跟交付的形态一起）。
- 体质试炼 T2 的做完模型一套、真跑 3 分钟命令的全栈测试：要组装根接上之后才在全栈上成立，随第二份。
- 司南的故障退避：第三份。

### 13.9 审读后的改动（cz 2026-12-02）

13.1、13.4–13.8 照写的定下；13.2 定下照这样。改了的只有 13.3：交付成功时先停掉还在跑的后台任务、返回里说停了几个（`tools.py` 的 `_stop_jobs`，适配层，不在体质路径上），13.3 照实改写。

## 十四、实现时定下的细化（1e 的第二份：求解会话的做完形态），等 cz 点头

这一份不碰体质：改的是适配层与功法 H1。合入后产品里仍不生效（14.10）。

### 14.1 落点

- 功法 `h1.solo@3`（本火修订，不升品阶）：求解形态多一层 `continuous`，只在任务级环境上的会话用（14.2）。
- 新提示词 `adapter/prompts/solve-continuous.md`：17 §5.2 的稿子，处境与“连续失败几次”是占位，开会话时填。
- 新模块 `adapter/src/paoding_adapter/situation.py`：处境（`Situation`）、续接词、越线、签名与“算不算失败”。
- 会话运行器：做完形态的会话没有轮数上限、没交付就停时原地续接（14.4）、停滞改成中断并续接（14.5）。
- 工具宿主：随工具返回多带三样（14.6），交付成功后抓环境清单（14.7）。

### 14.2 形态怎么写：一层覆盖，不另立形态

`forms.solve` 原样不动，加一项 `continuous`：提示词文件换成 `solve-continuous.md`、焦点不带接力序号、复述换一句、不接力、`max_turns` 为 0。会话运行器与任务包用同一个函数（`package.overlay`）把这一层盖上去，只有任务级环境上的求解会话盖（13.2 的三样同时成立）。班次模型的题、开在旧功法下的题、复核会话拿到的形态逐字照旧（零差迁移的常驻回归照旧过）。

不另立一团火或一个席位：同一个席位今天只能有一个形态（08 §5.2），而班次模型的题还在用独行。

`jobs`、`env`、`ask_human` 这一份仍不写进形态的工具清单，由代码按 `h3.base@3` 的 `continuous` 加上：写进去要先合静态验体那张表（#212，量具，单独一份）。所以 `h1.solo@3` 的端口清单也没加 `M1:ask`（求助的端口在 `h3.base@3` 上）。

引擎那一侧随之两处：原子表把 `forms.*.continuous` 映到新原子 `session.continuous`（做完模型下的会话形态），剖面里两维的 `by` 换成 `@3`。没有映到“结束条件”那个原子：它的规则族只认 `ends_on` 一个字符串，混进一个对象会把设计样例里候选与独行的冲突从“参数冲突”改判成“语义冲突”，判的不是同一件事。引擎的两份测试里，设计样例写成时的火版本（`h1.solo@2`）按“今天功法里同一团火”换算后再比，本火修订不改归属。两张表都在可以随引擎一起改的量具里；录音重录后只有输入摘要变了。

### 14.3 处境：每一条取自执行时读的那个值

| 处境里的 | 取自 |
| --- | --- |
| 钱 | 题的预算视图（上限、已花）；这个求解租约的预留与它名下的计量 |
| 收尾线 | `AdapterConfig.soft_line`，缺省 0.9，与哮天犬的 `SOFT_LINE` 由测试对齐 |
| 时间 | 题的墙钟上限与这一轮用掉的（内核的 `wall_used_ms`，等人的时候不算）；外部时限 |
| 执行环境 | `ensure` 的返回：镜像、核数与内存，宿主不够取了一半的照实写；镜像的一句话清单按基础规格名登记（`AdapterConfig.base_notes`） |
| 装包 | 执行层的 `system_packages`；虚拟环境的位置与执行层的那一个由测试对齐 |
| 网络 | 编给环境的规格：档位、放行的地址、包源表；有没有 `request_access` |
| 命令 | 执行层的 `WAIT_S`、`WAIT_MAX_S` |
| 一次请求 | `AdapterConfig.stall_s` |
| 连续失败几次换路 | `FAIL_STREAK = 3`，与任务页标“连续失败”的那个数由测试对齐 |

**一处与稿子不同：钱按这次会话的预留说。** 哮天犬叫收尾比的是租约的花费与预留（`dog.py`），不是题的总额。处境写成“这个任务一共 X，已用 Y，还剩 Z。这次会话从里面预留了 R，用到预留的 90% 时系统会叫你收尾交付”；越线提醒（14.6）也按预留算，与收尾同一个分母。**定下（cz 2026-12-02）：** 照这样，钱按这次会话的预留说，不让哮天犬改口径。cz 核过司南的预留规则：求解会话的预留是题里剩下的全部金额，所以“预留”与“题里还能花的”是同一个数，处境里两样都写了，没有瞒着智能体的地方。

处境随会话变（花了多少、还剩多少），所以这种会话的任务包①不再是同题内只追加的稳定前缀。做完模型一道题通常只有一个长会话，代价可以接受。

扩权那一段也换了一句：不再说“本任务开始时没有任何出站权限”（开题时题面地址已批、包源按档位放行，能访问哪些写在处境里）。

### 14.4 原地续接（17 §4.3 第 1 条）

会话没交付就停下时，运行器用同一个会话标识续接，续接词是“你还没有交付，也没有说卡住。这次会话的钱还剩…，时间还剩…。接着做……”。不再发“写笔记然后结束”。续接没有次数上限，真正的界限是预算。

停下的条件只有这几样：交付了；提交了要等的求助；被叫停或终止；软线到了（照现行做法一轮收尾交付，之后不再续）；CLI 自己出错退出（不是我们中断的）；一轮里一次模型请求都没有（再续也一样，交给司南按“什么都没做”处理，退避在第三份）；连续 3 次停滞（14.5）。

连续 3 轮“空转”（一轮里有模型请求、却一次工具调用都没有，代理工具与文件工具都算）：续接词换成三选一（接着做、交付、求助）。这是提醒，不是限制。

### 14.5 停滞（17 §4.4）

- 工具在途时不计时：工具宿主数着在途的调用（`busy`），不为 0 时停滞计时一直重置。一条命令前台跑 10 分钟不算停滞。
- 模型一侧超过 `stall_s` 没有任何输出：送 SIGINT 中断这一次请求，回头续接，不结束会话。中断 10 秒还不退就终止进程，照样续接。
- 连续 3 次停滞才按故障结束（`failed(stalled)`）；中间有一轮正常结束就清零。
- 班次模型的会话照旧：过了门槛即按故障结束，回合数照旧计。

### 14.6 随工具返回带的三样

- `crossed`：钱（按预留）或时间（按墙钟上限）用掉的比例越过 50%、75%、90% 那一次，带一句“时间已经用掉 75%，还剩 15 分钟。”一次越过几条只说最高的。不是每次都带。
- `hint`：同一个签名（`exec` 取程序名，别的工具取工具名；与任务页同一个规则）连续失败到 3 次，带一句“这件事（…）已经连续失败 3 次：换一条路，或者在 PLAN.md 里把它标成卡住，先做别的。”再失败 3 次再带一次；同一个签名成功一次清零，别的事成功不清零；转到后台、还没结束的不算成也不算败。
- `guidance`：人在会话进行中给的指导（17 §9.4 的“补送达”）：会话开始之后新出现的、没关的 `hint`，带原文与所答的求助编号，只带一次。会话开始时已有的在任务包里，不再送。

“已送达”在过程页上的那一条：工具返回本身就在会话记录里，人能看到哪一次返回带出了它。单列一条活动条目由 1f 的界面来做。

### 14.7 交付时的环境清单（17 §6.6）

交付成功之后，先停掉这道题环境里还在跑的后台任务（13.3），再在这道题的环境里跑一条清单命令（镜像清单的开头几行、python 版本、虚拟环境里 pip 装的、系统包与版本），它的留档由执行层登记（exec 类），编号放在交付返回的 `environment` 里。与交付同一个租约、紧跟在交付后面登记。抓不到（环境停着、命令出错）不影响交付。

它没有写进交付的事件体：那是体质路径上的改动。**定下（cz 2026-12-02）：** 照这样，环境清单紧跟交付登记、编号放在返回里，不给 `deliver` 加字段。

### 14.8 假 CLI 多了三样（测试用）

只说话、不调工具的一回合（`{"say": …}`）；第 n 次续接跑第 n 份步骤（`resumes`）；每一轮的提示词记在脚本旁，测试拿它看续接词。脚本所在目录只读时（模型容器）不记。

### 14.9 测试

- `adapter/tests/test_continuous_session.py`（20 条）：处境里的每个数与执行值一致、改了值就改了字；续接、没有轮数上限、空转换三选一、一次请求都没有就停、要等的求助停、不等的照续、软线一轮收尾；工具在途不算停滞、停滞中断并续接、连续 3 次按故障；越线只说一次、连续失败的提醒与清零、指导只送一次、环境清单与抓不到时照样交付。
- `tests/integration/test_situation_sources.py`：收尾线、虚拟环境的位置、连续失败的次数，与哮天犬、执行层、任务页那一边是同一个值。跨组件读，所以放在集成测试里。
- 第十三节的 14 条照旧过（交付后先停后台任务、再多一条清单命令，断言随之改）。

### 14.10 这一份合入后还不生效

组装根仍没有把任务级环境交给适配层（`task_envs` 缺省空）。接线与前面几份留着的放行（端口段的形状开关、题面地址开题即批、批了就开、包源表、`executor.bases.full` 的登记与镜像摘要、`soft_line` 与 `base_notes` 由组装根给）放在下一份，单独一份：那一份合入就是打开，审的东西不一样。

### 14.11 还欠的，照实写

- 组装根接线与打开：下一份。体质试炼 T2 的做完模型一套（量具，单独一份）与真跑长命令的全栈测试随它。
- **司南：会话以 `nothing` 结束、一次工具调用都没有的，按故障退避**（17 §4.3 第 4 条写着“1e 做”）。司南里现在没有这一段。cz 2026-12-02：放进接线那一份，并在那一份的说明里单列出来，别丢。
- 司南的故障退避（`h2.sinan@3`）：第三份。
- 停滞门槛按模型档案登记（17 §4.4 末条）：§16 第 9 条真机核对之前不做，缺省仍是一个数。

### 14.12 审读后的改动（cz 2026-12-02）

14.2、14.4–14.6 照写的定下；14.3、14.7 照推荐的做法定下（见各条）；提示词稿 `solve-continuous.md` 没有要改的。代码上随上一份（13.3）改了一处次序：交付成功之后先停掉还在跑的后台任务，再抓环境清单，清单里看到的就是停下之后的环境。司南对“`nothing` 且零工具调用”的退避记进了接线那一份的清单（14.11）。

## 十五、实现时定下的细化（1e 的第三份：司南的故障退避），等 cz 点头

这一份不碰体质：改的是司南、功法 H2，适配层与组装根各一处小改。17 §4.3 第 4 条的前半（会话接连没做事就失败）；后半（以 `nothing` 结束而一次工具调用都没有的也退避）按 cz 2026-12-02 的意思放在接线那一份（14.11），这一份不做。

### 15.1 落点

- 功法 `h2.sinan@3`（本火修订，不升品阶）：编排参数多一个 `backoff: {"base_s": 2, "cap_s": 300}`。开题时钉住 `h2.sinan@2` 的题照旧不退避。引擎的原子表多一个原子 `orch.backoff`（入位校验要每个参数键都有原子），剖面里 H2 的四行改指 `h2.sinan@3`；表项计数的初值另一份先抬（量具）。
- 司南（`loop.py`）：会话收回时记账、派工前查是否在退避；读 `backoff(pid)`，人点“立即重试”走 `retry_now(pid)`。
- 适配层：`SessionRecord` 加 `tool_calls`（这个会话调了几次工具；会话还没起来就失败的是 0）。契约 `SessionPort` 的说明跟着改：司南读 `status`、`release` 与 `tool_calls`。
- 组装根：给司南一个钟（`time.monotonic`）；挂两个端点（15.5）。

### 15.2 算哪几种

只算做完模型的题上的求解会话，并且这道题钉住的编排带 `backoff`。一个会话收回时：

- **一次工具调用都没有、并且以故障结束**（释放的结局是 `failed` 或 `expired`，或者会话线程里抛了异常、收不回记录）：接连的次数加一，下一次派之前等一档。
- **别的结局一律清零**：交付了、求助了、被叫停、`nothing`（这一份），以及**调过工具之后才失败的**。后一种是 17 §4.3 第 3 条“换一个会话”：会话做过事，出错的多半不是环境，马上换一个接着做，不计数。

收不回记录的那一种（线程里的异常）原因写异常本身；适配层按失败释放时写的原因（例如“执行环境起不来：……”）原样带出；都没有时写“会话以 某某 结束，一次工具调用都没有”。

内核的“正在重试”（`run_state` 的 `retrying`）照旧数以故障或过期结束的租约，不看工具调用；两边不一样的只有“调过工具才失败”这一种，司南马上换会话，状态在下一条事件就回到“在做”。

### 15.3 间隔

第 n 次接连失败之后等 `min(300, 2 × 2^(n−1))` 秒：2、4、8、16、32、64、128、256、300、300……第一次只等 2 秒：多数故障是一过性的，没必要让人多等；接连十次左右才到封顶。不停，不转人（17 §4.3）。

### 15.4 运行时事实，不进事件账

退避到第几次、下次什么时候只在司南的内存里（17 §4.6）。进程重启从零算：重启本身就隔了一段时间，账上那几条失败的租约仍让内核把状态写成“正在重试”。钟由组装根给，`loop.py` 仍不引入时钟模块（`test_loop_is_deterministic_code` 照旧过）；不给钟就不退避（单测与别的用法照旧）。

### 15.5 读与立即重试

- `GET /v1/problems/{pid}/retry` → `{"problem", "backoff": null 或 {"retry", "in_s", "wait_s", "why"}}`：下一次是接连第几次、还要等几秒、这一档的间隔、最近一次的原因。任何令牌可读。
- `POST /v1/problems/{pid}/retry`（只认人的令牌）：这一次不用等，下一轮就派。不清次数：再失败照旧往上一档。没在退避时回 409 `not_backing_off`。
- 调度日志每换一档记一行（“故障退避：第 n 次重试前等 x 秒（原因）”），等着的时候不重复记。

状态条上的“第 n 次重试，多久之后”与“立即重试”按钮随 1f。

### 15.6 合入后就生效的部分

这一份不经组装根的放行：做完模型的题（设置里 `lanes.exec_model` 指到做完模型）现在跑在按租约的沙箱上，沙箱起不来、模型端点连不上时，会话也是一次工具都没调就按失败释放。合入后这种情况按上面的间隔再派，不再一个接一个地起。别的情况与合入前相同。

### 15.7 证据

`sinan/tests/test_backoff.py`（11 条：间隔逐档到封顶、等着时不派、调过工具才失败的马上换且清零、线程异常也算、立即重试不清次数、按题分开、`done` 与 `nothing` 不退避、只在做完模型的题上、不给钟不退避、钉在上一版编排的题不退避而钉在这一版的退避、没有原因时的写法）；`tests/integration/test_stack_backoff.py`（2 条：读端点与立即重试、只认人的令牌、没在退避回 409）；`adapter/tests/test_task_env_session.py` 两处断言 `tool_calls`（起不来是 0，跑完是实际次数）。

### 15.8 还欠的，照实写

- 以 `nothing` 结束、一次工具调用都没有的也退避（17 §4.3 第 4 条末句）：接线那一份做了，见 16.6。
- 状态条与“立即重试”按钮：1f。

## 十六、实现时定下的细化（1e 的第四份：接线与打开），等 cz 点头

这一份合入就是打开：前几份留着的放行在有执行层的部署上一起开，之后由设置项说话。代码改动不大，审的是“开了之后会怎样”。

### 16.1 什么时候开：组装根有任务级环境

开不开只看一件事：这个部署有没有执行层（`executor.kind` 是 `docker`，组装根建了 `TaskEnvs`）。有就开，没有（`executor: none`，只看界面的部署）就照旧关着：规则进了授权范围也没有出口执行它，按租约的沙箱还会起不来（11.9 的理由）。不另设一个总开关：每一样各有自己的回滚设置项（16.2），总开关只会多一处要对齐的东西。

### 16.2 开的是哪几样，各由什么撤回

| 放行 | 落在哪 | 开了之后由谁说话 |
| --- | --- | --- |
| 做完模型的题接到任务级环境（13） | 适配层 `AdapterConfig.task_envs` | `lanes.exec_model`：指回班次模型，新开的题照旧用按租约的沙箱 |
| 题面写明的地址开题即批（006-7，11） | 起草服务 `KaitiService.stated` | `grants.statement`（缺即开） |
| 人批过的规则一律编进求解会话（006-9，11） | 适配层 `approved_open` | 不另设项：只在做完模型的题上，班次模型的题照旧 |
| 端口段与整台主机（006-8，10） | 内核 `Config.scope_spans` | **新设置项 `grants.spans`**（缺即开；写 `false` 即回到只收 `主机:端口`，写了另两种形状的开题拒 `not_enabled`）。设置页“授权”一节多一个勾选框，只在开了的部署上出现 |
| 包源表（1c） | 适配层 `packages`，每次编规格时读设置 | `net.packages`（缺即内置的那一张）；设置页那一节只在开了的部署上出现 |
| 执行容器装得了系统包（006-11） | `TaskEnvs(system_packages=)` | **新配置项 `executor.system_packages`**（缺省 `true`，只认 `true` 或 `false`）。只对之后建起来的环境起作用。按部署，不按题（12.5，cz 2026-12-02） |

`GET /v1/settings/sources` 的 `live` 多一项 `spans`，与 `statement`、`packages` 并列，设置页按它决定摆不摆那几样。

处境里写的停滞软线（14.3）由组装根给，取哮天犬叫收尾的那条线（`paoding_watchdog.dog.SOFT_LINE`）：两处同一个数，不会一边改了另一边没跟。

### 16.3 本机开题（`pd kaiti`）

本机这条路原先硬关着题面地址开题即批，理由与组装根相同（11.9）。#217 把硬关去掉、改由设置文件说话，并请 cz 看一眼：本机这条路不知道跑会话的那个部署有没有执行层。**定下（cz 2026-12-06）：** `pd kaiti` 加一个参数 `--statement-grants`，缺省关。题面地址开题即批只在接了执行层的部署上成立，这是一条部署事实，本机这条路不知道；内核的形状开关在这条路上本来就是关着的。缺省不批题面地址（设置文件里四个条件都成立也不批，开题零出站）；给了参数才按设置文件的 `grants.statement` 说话；参数说明里写明只给接了执行层的部署用。测试 `pd/tests/test_pd_kaiti.py`：`test_without_the_flag_the_address_in_the_statement_is_not_granted_at_open`（四个条件都成立、不给参数，授权范围只有工作区）、`test_with_the_flag_the_settings_file_decides`（给了参数，题面地址进范围并带来源；`grants.statement: false` 时照旧不批）。改动在 `pd/src/paoding_pd/kaiti.py`，不碰体质路径；单独一份，不占次序。

### 16.4 契约原文：01 §3 的 T2

9.8 留到这一份的那一句改了。现在 `main` 上实际执行的是：班次模型的题经闸门，做完模型的题经出口网关，题面写明的地址开题即入范围，所以“开题零出站”不再是实情。改成：出站只经执行层这一个出口（两种题各是哪一个写明）；超出授权的才拦；扩权只来自人或确定性名单；密钥那半句不变；零出站是一个档位（`declared`）。17 §12.3 那一句里的“每条连接留账”**没有写进去**：一期的出口网关只有访问摘要，逐条连接入账是二期的访问账，写进去就与实际执行的不一致。二期那一份再补。名字从“默认零出站与运行时扩权”改成“一个出口与授权”。

### 16.5 设置页

“授权”一节在开了的部署上多一项“访问范围里可以写一段端口（主机:低-高）或整台主机（主机:*）”，勾掉即写 `grants.spans: false`。没开的部署上不出现，与题面地址那一项同一个做法。模拟后端（`web/mock`）照开了的部署给 `live`。

### 16.6 单列：司南对“以 `nothing` 结束、一次工具调用都没有”的会话也退避

**cz 2026-12-02 交代放进这一份并单列（14.11）。** 17 §4.3 第 4 条末句。做完模型的题上，求解会话一次工具都没调就以 `nothing`（“没事可做”）释放，司南把它与故障同样计数退避：2、4、8……封顶 300 秒，原因写“会话以 nothing 结束，一次工具调用都没有”。不这样，组装根打开之后，一个起来就说“没事可做”的会话（提示词或模型出了问题）会一个接一个地起，每个都花一次模型调用。调过工具之后才以 `nothing` 结束的不算，并且清零：它看过环境才下的判断。交付、求助、被叫停照旧清零。

改动只在 `loop.py` 的一处判断（`nothing` 进了“算故障”的那一组），功法不换版：`h2.sinan@3` 的参数与说明没有变，退避哪几种结局是司南的读法。钉在 `h2.sinan@2` 的题照旧不退避。

证据：`sinan/tests/test_backoff.py` 的 `test_a_session_that_ends_with_nothing_and_no_tool_call_backs_off_too`（接连两次 → 2 秒、4 秒；调过 5 次工具后以 `nothing` 结束 → 清零）与 `test_a_delivery_does_not_back_off`（换掉原来把 `done` 与 `nothing` 一起列为“不退避”的那一条）。

### 16.7 证据

- `tests/integration/test_stack_wiring.py`（真容器，要 Docker、出口网关的镜像与 `python:3.12-slim`；CI 里不许跳过）：
  - `test_with_task_environments_the_assembly_root_opens_what_the_earlier_parts_left_closed`：有执行层时 `live` 三项都开；适配层拿到任务级环境、`approved_open`、软线；包源表缺即内置；起草服务与内核的开关开着；`grants.spans` 写 `false` 内核即关；`net.packages` 改了适配层下一次读到的就是新的。
  - `test_a_three_minute_command_on_a_run_to_completion_task_through_the_whole_stack`：17 §14 一期 CI 那一条，在全栈上（假 CLI、真容器、真出口网关）。一句话开题，题面里的 `svc.lab:8443` 开题即批，进了授权范围、编进这道题的环境（`env status` 里看得到）；`sleep 185; echo built` 5 秒后转后台，`jobs wait` 等到跑完、输出有留档（exec 类，`shell:background`），拿它当依据交付；状态落在“已交付”；会话跑在这道题自己的环境里，环境在题关之前一直在。本机用时见合并请求。
- `tests/integration/test_stack_kaiti.py`：没有执行层的部署（`executor: none`）三项都关，手动替它打开题面地址那一项后端口段照旧关着。
- `tests/integration/test_stack_config.py::test_system_packages_in_task_environments_is_on_unless_the_config_says_false`。
  - `test_an_environment_that_cannot_start_backs_off_two_steps_then_recovers_and_delivers`：16.10 的核对清单那一条，见那里。
- 原有的 11.9 两条（全栈上做完模型开着、组装根没放行时没有那张表）改成按“没有执行层的部署”说，断言不变。

### 16.8 全栈测试找出来的一处：CLI 等一次工具调用的上限

`exec` 与 `jobs wait` 至多等 600 秒才回（17 §6.5）。全栈测试第一次跑时，`jobs wait` 等 600 秒的那一步在假 CLI 里 30 秒就断了：会话异常结束，司南换一个会话，新会话照脚本又起一条 `sleep 185`，接连十来个会话、一个也没交付。真 CLI 等 MCP 工具也有上限（环境变量 `MCP_TOOL_TIMEOUT`，毫秒），不给的话缺省是多少要看版本。

改法：会话起 CLI 时把 `MCP_TOOL_TIMEOUT` 设成 `(WAIT_MAX_S + 120) × 1000`，即 720 秒（`adapter/src/paoding_adapter/backend.py` 的 `TOOL_TIMEOUT_MS`；比工具最长的等待多留两分钟给留档与网络）。假 CLI 认同名的变量（缺省仍是 30 秒），所以这条全栈测试会在上限给小了时红。**要在你的电脑上核一次：** 真 CLI 认不认这个变量、一次 600 秒的工具调用是否等得完（17 §16 那一类核对）。不认的话要另想办法，例如把工具一次最长的等待降到 CLI 的上限之内。

### 16.9 还欠的，照实写

- **`executor.bases.full` 的登记与镜像摘要**（12.7）：**第十七节做了（cz 2026-12-06 定的次序里的第一份）。** 原来写的是：做完模型的题缺省用 `full`、`env.baseline_ref` 带上镜像摘要、`base_notes`（处境里那一句镜像清单）由组装根给。要动起草的开题环境那一段（`qicao/src`，体质路径），单独一份。在那之前做完模型的题用开题时写的基础规格（缺省 `basic`，即 `python:3.12-slim`）。
- **资源上限由设置层给**（17 §6.5 的表）：现在一律是执行层的缺省（4 核、8192 MB、1024 进程，宿主不够时取一半并照实说）。
- **体质试炼 T2 的做完模型一套**（006-8、006-9、006-10、006-11 的末尾）：量具，单独一份。
- **用户命名空间映射的部署说明**（12.8）：随部署文档。
- **真的公网**（9.7）：这一份的全栈测试里的地址是测试网段上的，没有对着公网跑。
- 状态条、“立即重试”按钮与设置页以外的界面：1f。

### 16.10 合 #216 时 cz 要带上的四条（cz 2026-12-02），逐条

**一、退避只挡求解会话。** 原来 `pick` 选到 `solve` 而在退避，整道题就等；这时若还有复核可派（交付之后人追问、紧接着环境出故障），复核也陪着等，最长 5 分钟。现在 `solve` 在退避时把它从候选里拿掉、照常挑别的，都不剩才回 `{"wait": "backoff", ...}`。改动在 `sinan/src/paoding_sinan/loop.py` 的 `pick`。测试 `test_backoff_holds_back_only_the_solve_session_and_a_review_still_goes_out`：开了复核的做完模型的题，交付、人追问、求解会话一次工具都没调就失败；这时 `pick` 给复核，复核跑完只剩求解会话才等，钟拨过 2 秒再派求解会话。这条在旧的 `pick` 上红。

**二、以 `expired` 结束、一次工具都没调的也退避，补测试。** 判定原来就算这一种，没有测试盖住。`test_a_failed_or_expired_session_without_a_tool_call_backs_off[failed|expired]`：`expired` 那一格走真的那条路，哮天犬把租约判过期（图服务的钟拨到租约的到期时刻，`expire_lease`），会话交回的记录是适配层在这种情形下给的样子（状态 `expired`、结局 `failed`）。

**三、司南对“以 `nothing` 结束且零工具调用”退避。** 见 16.6。

**四、`add_intent` 的 `needs_scope` 里三种形状都不是的地址当场拒。** 体质改动，`graph/src/paoding_graph/reducer/intent.py` 加 5 行：与开题同一道检查（`shape_fault`），理由里写明三种写法与原文。原来照收，图服务替它申请时形状不对被拒，这条 Intent 一直等着（10.9 记的那一处）。测试 `graph/tests/test_scope_spans.py::test_an_address_that_is_none_of_the_three_shapes_is_refused_in_needs_scope`（七种写错的写法 × 三种部署 × 会话与人；写对的照收），旧代码上七格全红。校验只在提交时做，旧日志的重放不受影响。

**核对清单那一条：全栈上真的走完“退避 → 恢复”。** `tests/integration/test_stack_wiring.py::test_an_environment_that_cannot_start_backs_off_two_steps_then_recovers_and_delivers`。这道题的基础规格指向一个写法不对的镜像（容器服务当场拒，不去拉），求解会话起执行环境就失败、一次工具都没调；司南记第 1 次退避（2 秒，原因里写着执行环境），钟不拨就不起新会话（真等 3 秒核过）；钟拨 2 秒，第 2 个会话同样失败，第 2 次退避 4 秒；把基础规格指回能用的镜像，钟拨 4 秒，第 3 个会话起来、跑命令、交付，退避清零。等待用的是可拨的钟：组装根给司南的钟换成了 `Stack.sinan_clock`（缺省 `time.monotonic`），测试换成可拨的。本机 14 秒。

## 十七、实现时定下的细化（full 镜像登记与摘要），等 cz 点头

cz 2026-12-06 定的次序里的第一份（16.9 欠的第一条；其后是 1f、T2 试火集的做完模型一套）。合入即生效：有执行层的部署上，做完模型的题缺省开在能力完整的镜像 `full` 上，开题时记下镜像摘要；处境里那句镜像清单从实际起的镜像里读。

### 17.1 落点

- **起草**（体质，`qicao/src/`）：`Settings.continuous_env`，`{base, baseline_ref}`。它是部署事实，不从设置文档里读（设置里写了也不作数，有测试）。给了、`lanes.exec_model = continuous`、这道题进开放道时，开题的 `env` 用它，出处账多一行 `env`（注“做完模型的题：部署登记的镜像，摘要取开题这一刻的”）。
- **组装根**（新文件 `scripts/image_registry.py`；`stack.py`、`kaiti_hub.py`）：登记与缺省、撤回开关、起草时查摘要、读镜像里的清单、`/healthz` 一项。只在有执行层的部署上接（与第十六节的放行同一个条件）。
- **适配层**（`adapter/src/paoding_adapter/session.py`）：按摘要起（`image_of`），处境里的镜像名（`image_label`）与那句清单（`AdapterConfig.image_note`，换掉了按基础规格名登记的 `base_notes`）按实际起的镜像。

### 17.2 摘要是什么、什么时候取、起的是哪一版

- **摘要取容器服务给的镜像 Id**（`docker image inspect -f '{{.Id}}'`，`sha256:` 加 64 位）。本机建的镜像没有仓库摘要（`RepoDigests` 要推送或拉取之后才有），Id 是本机唯一能拿来起容器的那个：`docker run sha256:…` 起的就是这一版，不在即报“No such image”（本机核过）。经典存储与 containerd 存储下 Id 都是这个形状；不带前缀的（有的容器服务这样给）补上前缀。
- **起草时取，写进开题批次**：`env = {base: full, baseline_ref: full@sha256:<64 位>}`。每次起草问一次容器服务，几秒内的重复询问用上一次的结果（一次起草要问好几次设置）。`baseline_ref` 是开题事件体里的字段，进了事件账就是“这道题开在哪一版上”的记录，事后查得到（17 §6.3）。
- **适配层按摘要起**：`baseline_ref` 写成 `<基础规格名>@sha256:<64 位>`、名字与 `base` 相同时，起那个摘要；别的写法（旧的 `basic@1`、摘要记在别的名字上、摘要不完整）照旧按 `bases` 映射。所以 `paoding-full:1` 后来指向重建的一版，已经开的题不跟着换，环境重建时起的仍是开题那一版；之后开的题记新的摘要。复核会话（按租约的沙箱）同样按摘要起。
- 为什么在起草时取、不在环境起来时取：取在开题时，记录与执行是同一个值；取在环境起来时，开题事件里就没有它，要另找地方记。

### 17.3 处境里那句清单：从实际起的镜像里读

- 原来是组装配置里按基础规格名登记一句话（`base_notes`），写的人说装了什么，与镜像实际装了什么是两个来源。现在适配层把实际起的那个镜像（摘要或名字）交给组装根，组装根在这个镜像里跑一条只读、不联网的命令（`image_registry.LIST_CMD`），读它自己带的清单：`/etc/paoding/<名>/apt.txt`、`pip.txt`（建镜像时拷进去的那两份）与 `manifest.txt` 的系统一节，拼成一句：系统与 python 版本；系统包；装进系统 python 的库。只写名字，版本全表用 `env` 看。按镜像 Id 缓存，同一版只读一次；读不到这一次不写，下次再读。真镜像上这句话约 380 字（24 个系统包、12 个库）。
- 处境里镜像那一处写 `full@sha256:<前 12 位>`，全文在 `env status` 的 `image` 与 `baseline_ref` 里；按名字起的照旧写名字。没有清单文件的镜像（`basic`）不写那句清单，处境与这一份之前逐字相同。

### 17.4 登记、缺省、撤回

| 配置项 | 缺省 | 说明 |
| --- | --- | --- |
| `executor.bases` | `basic: python:3.12-slim`、`full: paoding-full:1` | 配置里写的、组装根参数给的，都逐项盖在缺省上（原来是整张替换），所以只写了 `basic` 的旧配置也登记了 `full` |
| `executor.continuous_base` | `full` | 做完模型的题开在哪个基础规格上。写 `basic` 即撤回；写没登记的名字，启动即报错 |

- **撤回**：组装配置里写 `executor.continuous_base: basic`，重启。之后开的题回到模板缺省 `basic@1`，开题批次与这一份之前逐字相同，不问容器服务（有测试）。**已经开在 full 上的题照旧起开题时那一版**（摘要在事件账里）；要它们也回到 basic 只能关题重开。没有放进设置页：这台机器上有没有这个镜像是部署事实，与 `executor.system_packages` 同类。
- **镜像没建**：起草时查不到，这一次开在 `basic@1` 上；日志在状态变了时记一条（怎么建、怎么撤回），`/healthz` 的执行层一项写 `continuous: {base, image, missing: true, using: basic}`，不算故障（执行层照常能用）。建好之后下一次起草就用上，不用重启。
- **开题时记下的那一版后来被删了**（`docker image rm`、清理）：环境起不来，会话一次工具都没调就失败，司南按故障退避，原因“镜像不存在或拉不到”。重建同名镜像通常得到别的 Id，救不回这道题，只能关题重开。删旧版之前先看有没有题还开在它上面。这一条也写进对照准备文档。
- **本机 `pd kaiti`** 不知道部署的镜像，开在模板缺省上（与 16.3 同理）。

### 17.5 证据

- **真执行环境**（`tests/integration/test_image_full_open.py`；CI 的 image-full 流程，x86 与 ARM64 两种运行器各一遍，那里镜像不在即失败）。全栈、真容器、真出口网关：一句话开题，开题批次的 `env` 带着镜像此刻的 Id，出处账有那一行，`/healthz` 写着；**开题之后把登记的名字改指别的镜像**，求解会话的环境照旧起开题时那一版（`env status` 的 `image` 就是那个 Id，环境里有 `/etc/paoding/full/manifest.txt`）；镜像自己那份清单里的每个系统包都装着、每个库从工作区的虚拟环境里 import 得到；处境里那句清单与从镜像里读出来的逐字相同；交付时抓的环境清单里有镜像的系统一节。云端这台够不到系统包源、建不了真镜像，本地用一个替身跑过（`python:3.12-slim` 加清单文件，清单只列它本来就有的几样；`PD_FULL_IMAGE` 指向它），11 秒；真镜像在 CI 上跑。
- **全栈**（`tests/integration/test_stack_wiring.py::test_run_to_completion_tasks_open_on_the_digest_of_the_registered_image_and_basic_rolls_it_back`，平时的 ci，不许跳过）：登记一个在的镜像为 `full`，开题批次记下它的 Id、`/healthz` 写着；`continuous_base: basic` 回到 `basic@1`、没有出处行；登记一个没建的名字，开在 `basic`、`/healthz` 写 `missing`。
- **起草**（`qicao/tests/test_continuous_env.py`）：开在登记的镜像上并有出处行；没给、班次模型时输出与之前逐字相同；有判据的题照旧；设置文档里写了不作数。
- **组装根**（`tests/integration/test_image_registry.py`，容器服务用替身）：清单拼成一句；重建之后记新的摘要；镜像不在时开在模板缺省、日志只在状态变了时记、建好之后下一次就用上；撤回时不问容器服务；几秒内只问一次；不带前缀的 Id；清单按 Id 缓存、读不到不记住。`tests/integration/test_stack_config.py`：两个配置项的缺省、逐项盖上去、写错即报错。
- **适配层**（`adapter/tests/test_continuous_session.py`）：开在摘要上的题起的就是那一版、清单按实际起的镜像查、处境里写 `full@sha256:<前 12 位>`；`image_of` 的五种写法。

### 17.6 重录与量具

- 内核没动，黄金日志不用重录：`tests/fenjue/record_goldens.py --check` 的输出与 main 上逐字相同（curate、knowledge、open_lane 三道各有几份“重录不出来”，main 上同样，与这一份无关；冻结的日志由 `test_t4_zhang.py` 逐份重放，过）。
- 功法、提示词、引擎都没动，引擎的录音不用重录。
- 量具零行：`ci/check_liangju.py HEAD^1 HEAD` 不启动（量具没有改动）。按它的分区数这一份的改动行数：量具 0、量具（可随引擎）0、体质 9（加 8 减 1，即第四节那一行）、被量 228（适配层与组装根）、其他 551（测试与文档），没有没归类的文件。

### 17.7 请你看的

1. **撤回只管之后开的题**（17.4）。已经开在 full 上的题要回 basic 只能关题重开；推荐就这样，不另做“按题改镜像”（那要在事件账里改开题时定下的东西）。
2. **记下的那一版被删了救不回**（17.4）。也可以让适配层在摘要不在时退回登记的名字并照实说；推荐不退：退了，事件账里记的与实际起的就不是一版了。
3. **处境里那句清单的长度**：全列名字，约 380 字。要短可以只列库与几样主要命令，你定。

### 17.8 还欠的，照实写

- 1f（状态条、“立即重试”按钮等界面），然后 T2 试火集的做完模型一套（量具，单独一份），次序照 cz 2026-12-06 定的。
- 16.9 里其余几条（资源上限由设置层给、用户命名空间映射的部署说明、真的公网）没动。

### 17.9 审读后的改动（cz 2026-12-06）

- **三处都照推荐定**：撤回只管之后开的题，不做按题改镜像；记下的那一版被删了不退回登记的名字（账上记的必须就是实际起的），原因照旧写“镜像不存在或拉不到”、按故障退避，对照准备文档里写“删旧版之前先看有没有题开在它上面”；处境里那句清单全列（cz 用真镜像量过，378 字，一段会话只付一次）。
- **改了一处**：`StackConfig.load` 的参数给 `bases` 时还是整张替换，与配置文件“逐项盖在缺省上”不一个规矩；“登记了没有”的检查排在参数盖完之后，参数里没写 `full`、`continuous_base` 缺省又是 `full`，启动即报错。打红的是 `test_stack_wiring.py::test_an_environment_that_cannot_start_backs_off_two_steps_then_recovers_and_delivers`（它只给了 `basic` 与 `broken`）。现在参数给的也逐项盖上去（缺省 ← 配置文件 ← 参数），检查仍在，写没登记的名字照旧启动即报错。那条测试原样过：本机没有 `paoding-full:1` 与打上替身之后（开题记下 `full@<摘要>`，测试把基础规格改成 `broken`，按名字对不上就按登记的名字起）各跑一遍，都过。新加 `test_stack_config.py::test_bases_given_as_a_parameter_follow_the_same_rule_as_the_config_file`。体质行数不变（改的是组装根与测试）。

## 十八、实现时定下的细化（1f：任务页顶部状态条），等 cz 点头

cz 2026-12-06 定的次序里的第二份（full 镜像之后、T2 试火集之前）。主体在界面（`web/`，不是体质路径）；体质只多一样：账本视图带上这一轮的钟。17 §14 写的 1f 另两件（新建页“开题后直接可以访问”一行、结构一栏顶部“开题时即可访问”）随 #205 已经在了。

### 18.1 体质一侧：账本视图带上 `run_clock`

- **落点**：`graph/…/views.py`（`_run_clock`，挂在 `budget` 上）、`wire_schema.py`（`RunClock`，`BudgetResponse` 的可选字段 `run_clock`）。与状态视图的 `run` 同在同不在：关了的题、班次模型的题都没有。
- **为什么在账本里、不在状态视图里**：起初放在状态视图里，CI 上 `tests/fenjue/test_t4_zhang.py` 红了 20 份：黄金日志冻结了各题状态视图的摘要（焚决 R1），做完模型那一份（`exec_model.json`）每一步都带 `run`，多一个字段摘要就变。冻结的日志不许改，所以挪到账本视图：墙钟本来就是账本的一项（`wall.cap_s`、`wall.elapsed_s` 已在那里），账本视图不进黄金日志的摘要。网页从合并读的 `budget` 那份取，事件流每来一条事件账本都会变（`elapsed_s` 跟着事件时钟走），所以钟与 `run` 同时刷新。
- **字段**：`wall_used_s` 这一轮用掉的墙钟（从开题或最后一次追问起，扣掉要等的求助等人的时段，会话还在途的那段照算）；`wall_cap_s` 题的墙钟上限；有时限的题另带 `deadline_at`（毫秒）与 `deadline_source`（`local` 开题时给的，`external` 外部平台给的；外部时限还没绑定时不带）。
- **为什么要内核给**：17 §9.1 要条上写“已工作多久、距时限多久”。前端手里只有预算视图的 `wall.elapsed_s`，它从开题算起，追问之后、等求助的时段都不对；由前端从事件里自己推，就违反了“状态由内核派生，前端不推断”。这里用的是 `work.wall_used_ms`，与哮天犬判到点、处境里告诉会话的是同一个函数，三处说的是同一个数。“现在”取视图所在序号的事件时钟：回放时就是那时的读数，不读本机时间。
- **性质**：增。视图多一个只读字段，不进等级、消费门与画像，不改任何校验与派工。算 006-4 的延伸，变更表那一行不改，记在这里。
- **体质行数**：加 39 减 1（`views.py` +17，`wire_schema.py` +22 −1）。

### 18.2 条上写什么、人能做什么

页头下方、四栏之上，只在做完模型、没关的题上出；班次模型的题与关了的题，页面与这一份之前相同。状态只取服务端给的 `run`：开题事件带 `exec_model` 而服务端没给 `run` 时，照实写“读不到智能体现在的状态”，没有按钮，不由前端猜一个。

| `run` | 条上那一句 | 按钮 | 下面那一块 |
| --- | --- | --- | --- |
| `working` | 智能体在做 | 停下、指导 | 它在做的那一项；已工作、已花与上限、距时限、距截止 |
| `scheduling` | 正在安排下一步 | 停下 | 同上的读数 |
| `retrying` | 执行环境起不来，正在重试 | 立即重试、停下 | 原因、第几次重试、多久之后；读数 |
| `asked` | 智能体停了，在等你 | 回答、关闭 | 问了什么、试过什么、要你给什么，就地回答 |
| `halted` | 你叫停了 | 继续、关闭（会话还在收尾时只有关闭） | 说一句接着做什么；收尾时写“大约 1 分钟内交出已有结果”（哮天犬的 `HALT_GRACE_S`） |
| `exhausted` | 预算用完 / token 用完 / 时间用完，停了 | 追加预算继续（时间用完的是继续）、关闭 | 追加金额或 token，加一句话 |
| `delivered` | 已交付，等你看 / 交了一部分，等你看 / 受阻了，交了说明，等你补 | 追问、不采纳、采纳 | 一个链接换到“结果”一栏 |

另有“有申请等你批”（`requests_pending`，可与任何一种并存）：条转成琥珀底，那一句后面写“· n 项访问申请等你批”；下面那一块有醒目的一行，“逐个批”在条上展开现有的扩权卡（批、拒、改宽都在卡上），多项时一项项翻。

- **同一件事一页只有一处**：做完模型的题，页头不再另写状态，也不另放停下、采纳、给出指导；求助、额度用完、叫停这三种人工项与等批的申请不在上方待办与横幅里另列。
- **停在等你时底部不放输入条**（求助、叫停、额度用完）：让它接着做的那一句写在条上。不然人在底部“补充一句”里写了，任务却不会动（这三种状态下内核不派工，要的是回答或追问）。
- **它在做的那一项**：一期没有计划工具，取在途会话最近一句自述与正在跑的工具调用，与今日页同一来源，5 秒一读；读不到照实写，回放读那时的。
- **求助的材料**没有另外的上传口：贴在回答里（账号名、路径、一段日志），与“补充一句”一样进它下一次工具返回。没停下等的求助折在“它还问了 n 件事（没有停下等，在接着做别的）”里，同样能答。回答走 `hint` 带 `answers`，与 `pd` 同一组字段。
- **继续与追加**走 `follow_up`，没有交付时内核记 `resume`；金额与 token 各填各的，内核拒了（例如追加后超过单题硬顶）原因照实写在表单下面。
- **立即重试**是司南的运行时动作（`POST /v1/problems/{pid}/retry`），不是提议、不进事件账；点了马上重读退避。司南不在退避时照实说“它已经在重试了，不用再点”，司南没有应答时写明读不到重试的安排。回放里不读退避。
- **关闭**走采纳与否的那张确认框，记“不置评”（`feedback: none`），四顾照旧逐条确认。
- **待办页与今日页**：三类人工项有了说法与单字印（求助“答”、额度用完“额”、叫停“停”）；标了要等的求助写成“智能体停了，在等你回答”；“去处理”直接到任务页，不开卡片（17 §9.1：醒目的两种同时出现在待办与首页）。

### 18.3 深色、窄屏、读不到、还在读

- **深色**：颜色全用主题变量，三义照旧（蓝在做、琥珀等你、绿交付；系统在重试用中性色）。亮、暗、高对比三套主题 axe 全过。
- **各宽度都吸顶**（cz 2026-12-06，见 18.6 第 4 条）：只吸上面那一行，高 48px、按钮不换行，那一句放不下就省略；下面的细节块（回答、继续、追加、逐个批）照常滚走，点条上的按钮时滚回来、输入框露在条下面。标签条、过程的进度带往下让出这一行（`--rb-h` 在有条的页面各宽度都定义）；两侧外边距遮住，下面滚过去的东西不从条边露出来。
  - **宽屏（1100 以上）**：正文是自己的滚动盒（`.tk-scroll`），条吸在这个盒的顶上，不是整页顶；盒的 `scroll-padding-top` 是条高加标签条，锚点与“点按钮滚回来”都停在它们下面。
  - **窄屏（≤1100）与手机**：整页滚动那一套原样：吸顶的范围是整页，滚到排在正文下面的右栏、时间轴时条还在顶上；手机上贴边铺满。
- **读不到**：服务端没给 `run`（上面说过）；求助的内容、退避、它在做的那一项读不到时各自写明。
- **还在读**：各块写“读取…”。连接断开写“连接断开，停在 seq N：上面是那时的状态，现在可能已经变了”，按钮不可用；回放写明是 seq 几时的状态，按钮与输入框全不可用。

### 18.4 假后端与内核对照

网页的测试都跑在假后端上，假后端里那份 `run_state` 与 `/work` 是内核的镜像。这一份加了对照：`web/tools/record_run_parity.py` 用内核把两道题走遍七种状态（三种额度、两种交付结果、有申请等批、叫停的两个阶段、两次故障），逐步录下事件、`run` 与人的待办，共 23 步（`web/tests/fixtures/run-parity.json`）；`web/tests/runparity.test.ts` 把同一串事件喂给假后端，逐步比，全同。内核的规则改了就重录，这条测试会指出假后端哪里要跟着改。

### 18.5 证据

- **内核**（`graph/tests/test_exec_model.py`）：`test_the_budget_view_carries_the_round_clock_the_watchdog_uses`（开题时 0/3600，状态视图里没有这一项；要等的求助等人的时段不算、答了接着算；哮天犬的到点标记在这个读数到上限之前被拒；叫停后继续从 0 起；关题后与 `run` 一起没了；班次模型的题没有）、`test_the_round_clock_carries_the_deadline_when_the_task_has_one`。
- **网页组件**（`web/tests/runbar.test.tsx`，23 条）：每种状态的那一句与按钮；就地回答（停下等的与没停下等的）；叫停的两个阶段；追加金额、追加 token、时间用完不要追加；内核拒了的原因；立即重试、司南不在退避、司南没应答；交付后换到结果；条上逐个批申请、批完就收；读不到、回放（不读退避）、断开；待办页的说法与链接。
- **对照**：`web/tests/runparity.test.ts`。
- **浏览器**：`e2e/cockpit.spec.ts` 新加四条（停下等你时就地回答、待办页同时列出；预算用完追加继续、出了故障立即重试；390 与 900 宽时吸顶、高 48px、标签条在它下面、滚到页底也在、没有横向滚动）。`e2e/a11y.spec.ts` 新加三套主题各一条（七种局面、条上展开的扩权卡、写了回答、手机吸顶、宽屏吸顶）。
- **宽屏吸顶**（cz 2026-12-06 的验收，`e2e/cockpit.spec.ts`，1440×900 真浏览器，都在正文够长、滚得过页头的任务上）：
  - 往下读一段与滚到时间轴底部，条都贴在正文滚动盒的顶上、高 48px，标签条紧贴在它下面不重叠，细节块滚到条后面，时间轴看得见，没有横向滚动；
  - 三种停下状态（求助、叫停、花完被停）各一条：滚到底再点条上的按钮，回话的输入框拿到焦点，在条下面、在盒子里，正中那一点上没有别的东西盖着；
  - 回放：条照常显示、照样吸顶，条上的按钮全不可点；
  - 三套主题 axe 各加两次扫（宽屏滚到底、点了回答），见上一条。原有两条扩权卡的用例（做完模型的题）改从条上点开：这样的题不再有横幅。

### 18.6 请你看的

1. **页头不再另写状态**（做完模型的题）：推荐。同一件事两处写，迟早不一致。
2. **停在等你时底部不放输入条**：推荐，理由在 18.2。
3. **求助的材料贴在回答里，不另做上传口**：推荐。内核里提示没有附件，要做得另加一条路；贴进去的材料进它下一次工具返回，与“补充一句”同一条路。
4. **宽屏上条吸不吸顶**：原稿只有窄屏与手机吸顶（§9.1 原文只要求手机）。**cz 2026-12-06 定：宽屏也吸**，吸在正文滚动盒的顶上，只吸上面那一行；`--rb-h` 各宽度都定义，标签条与进度带往下让，锚点跳转的 `scroll-padding` 跟着改；窄屏整页滚动那一套原样保留。§9.1 改为“各宽度都吸顶”，做法见 18.3，验收见 18.5。
5. **“关闭”记不置评**（`feedback: none`）：在求助、叫停、额度用完时关，人没有对交付表态。推荐。

### 18.7 重录与量具

- 内核只多一个视图字段，事件、校验、派工都没动，状态视图与 `/work` 逐字节不变：冻结的黄金日志照旧逐份回放（`tests/fenjue/test_t4_zhang.py`），引擎的录音不用重录；`ci/check_liangju.py` 不启动（量具零行）。
- 按它的分区数这一份的改动行数：体质加 39 减 1（18.1）；其余都在“其他”（`web/` 与测试、文档）；被量零行、没有没归类的文件。

### 18.8 还欠的，照实写

- “它在做的那一项”一期取会话最近一句自述与工具调用；二期有了计划（006-15）之后换成计划里在做的那一项。
- 次序里的下一份：T2 试火集的做完模型一套（量具，单独一份）。

## 十九、实现时定下的细化（伴随服务：中继晚起或重建之后接回任务网络），等 cz 点头

cz 2026-12-06 的评测基建四件里的第一件，插在次序之外的一份小的。第二轮七智能体评测里，做完模型的题连评测台的中继，规则批了、风险 r1，执行环境里名字就是解析不到；评测驱动那边写了一个守护程序，每次建环境之后把中继补接进任务网络。这一份把这一步做成执行层自己的本事，守护程序可以退役。

### 19.1 为什么解析不到（真栈上复现过）

006-10 的出口网关对“名字是本机容器”的规则，是在编放行表的那一刻（建环境、范围变动、每次派工的 `ensure`）问一次容器服务定的，是就把它接进 `<sid>-net`（别名是这个名字），网关向容器服务自带的解析器问它的地址。只接这一次，于是有两种情形接不上：

- **中继比环境晚起。** 编放行表那一刻它不是容器，名字当外面的名字去解析，问不到；之后它起来了，放行表不重编，照旧问不到。
- **中继被删了同名重建。** 旧容器连同它在 `<sid>-net` 上的那一头一起没了，新容器不在这张网络上。

两种在执行环境里都是 `Name or service not known`（或 `No address associated with hostname`），要到下一次派工、范围再变一次才接上；做完模型的一个会话可以跑几个小时，这段时间里就一直连不上。用全栈（假 CLI、真容器、真出口网关）各复现过一遍；班次模型按租约的沙箱里中继重建是另一种样子（闸门记着旧地址，连接超时），见 19.6。

### 19.2 做法与取舍

组装配置加一项 `executor.companions`（本机容器名的列表，缺省没有），交给 `TaskEnvs(companions=…)`。登记了的伴随服务：

1. **规则写到它的名字，就按本机容器办，不论那一刻它在不在**（`_plan`）。不在时 `network connect` 失败照旧不算错，网关照样把它当本机名字，向容器服务的解析器问。
2. **清扫钩子每轮看一眼**（`tend` 开头的 `_mend`）：在跑的环境里规则写到它、而它不在这张网络上的，接回去。每轮每个伴随服务问一次容器服务；它不在就等它起来。拿着锁的环境（正在建、对齐、休眠）这一轮跳过，它们自己会对齐。巡查间隔是 `dog_interval_s`（缺省 2 秒）。

考虑过、没有选的：

- **建环境时无条件把伴随服务接进每张任务网络**（照守护程序那样）。接了也不放行（规则里没有它，网关不答它的名字、不放它的地址），可是任务网络上多了一台题没批过的容器，它能主动连进执行环境。选“规则写到它才接”：与 006-10 对本机容器的做法一致，网络上只有批过的东西。代价是没有规则的题用不上它，这本来就该先批。
- **盯容器服务的事件流**（`docker events`），中继一起来就接。更快，但要多一个长连着的子进程和它的断线重连；巡查本来每 2 秒一轮，接回最多晚一轮。
- **按名字映射到别的容器**（名字是 `pd-relay-8810`、容器叫别的）。评测用的中继容器名就是题里写的名字，用不上；要用时再加，按租约的沙箱也要一起认这张表。

### 19.3 不变的

- **授权只看规则**：登记不放行。规则里没有它的题，不接、名字不答（`egress_denied`）；规则撤了照旧当场摘下来，巡查也不再接回去（有测试）。
- 没登记伴随服务的部署（缺省）行为逐字不变；按租约的沙箱（`runtime.py`）没动。
- 销毁、休眠时照旧只把它从网络上摘下来，不动它本身。

### 19.4 体质改动，逐行

只有 `executor/src/paoding_executor/taskenv.py` 一个文件，加 44 行、减 2 行：

| 处 | 行 | 做什么 |
| --- | --- | --- |
| `TaskEnvs.__init__` 的参数 | 加 1 | `companions: tuple[str, ...] = ()` |
| 同一处的说明 | 加 4、减 1 | `companions` 那一段三行；原来说明的最后一行只是把结束的引号挪到了新的最后一行（记一减一加） |
| `__init__` 里 | 加 1 | `self.companions = frozenset(...)`，名字一律小写（放行表里的名字也是小写） |
| `_plan` 认本机容器那一处 | 加 2、减 1 | 原来的一行条件拆成两行，多一个“或者它是登记的伴随服务” |
| 新的 `_networks` | 加 7 | 一台容器接着哪些网络；容器不在返回 None（与 `_attached` 不同：那个把“不在”当成空集，这里要分清“不在，等它起来”） |
| `tend` 开头 | 加 1 | 每轮调一次 `_mend` |
| 新的 `_mend` | 加 28 | 见 19.2 第 2 条。不抛：问容器服务、接网络都用 `_try` |

### 19.5 证据

- **执行层**（`executor/tests/test_companions.py`，真容器、真出口网关）：
  - `test_a_companion_rebuilt_under_its_name_is_put_back_on_the_task_network_by_the_next_round`：连上，重建后解析不到，巡查一轮之后又连上；这一轮没有动任何环境；销毁时只摘网、不动它本身。
  - `test_a_companion_that_is_not_up_when_the_environment_is_built_is_put_on_once_it_starts`：建环境时它不在，环境照常建成；它起来后巡查一轮连上。
  - `test_without_the_registration_a_target_that_starts_late_waits_for_the_next_dispatch`：对照，没登记时巡查不管，下一次 `ensure` 才连上。
  - `test_registering_a_companion_grants_nothing`：没有规则不接、不答；批了连上；撤了摘下、巡查不再接回去。
- **全栈**（`tests/integration/test_companions_e2e.py`）：一句话开题，题面里写着中继的地址，开题即批（r1，命中风险表），做完模型的求解会话第一条命令取到 v1；中继被删了同名重建（回 v2），同一个会话的下一条命令不靠任何手工步骤按名字取到 v2，交付。把登记去掉跑同一条，第二条命令 60 次都是 `Name or service not known`。
- **组装配置**（`tests/integration/test_stack_config.py::test_companions_are_a_list_of_local_container_names`）：缺省没有；不分大小写、重复的只记一次；单个名字、带端口、地址、不是容器名的形状都报错。

### 19.6 请你看的

1. **规则写到它才接，不是建环境就接**（19.2 第一条没选的）。推荐这样；你要照守护程序那样无条件接，改一处即可。
2. **按租约的沙箱不看这张表。** 班次模型的题与复核会话的闸门起来时记下中继的地址；中继中途重建，这个沙箱剩下的时间里连不上它（闸门还指着旧地址，重建出来的容器也不在这个沙箱的上游网络上）。班次模型的题要等下一个租约（至多 600 秒）。复核会话没有下一个：每份交付只派一次复核，这一次里要连中继的自检记成 fail 或 not_rerun；起沙箱那一刻中继正好不在，沙箱起不来，这份交付就没有复核读数。复核核对主张靠读留档，不连中继；答案与题的状态都不受影响（2026-12-07 在本机按租约真起沙箱核过）。cz 2026-12-07 定：不另开一份补，对照跑时中继整批都在、跑的途中不重建。真要补，闸门得能换上游地址，是 `runtime.py` 里的另一份。

### 19.7 量具与重录

- 量具零行。内核没动，黄金日志不用重录；功法、提示词、引擎都没动。
- 组装根 `scripts/stack.py` 加 32 行（配置项、交给 `TaskEnvs`、启动时问一次伴随服务在不在、不在就在日志里说）；配置样例 `scripts/e2e/config.yaml` 加 2 行注释。

## 二十、实现时定下的细化（题面里要交互的地址：起草不再把它当材料），等 cz 点头

cz 2026-12-06 的评测基建四件里的第二件。第二轮评测那道题的题面是“给一个地址、照它的要求与它交互拿答案”，起草把地址当成了纯材料，开出的批次不带那条网络规则，会话里再申请已经晚了。

### 20.1 哪几种写法开不出（探针）

做完模型、题面地址开题即批打开、风险表里中继记 r1，用不调模型的起草跑十一种“给地址、照要求交互”的题面。八种开得出：正文里的地址、网址、`` `nc 主机 端口` ``、只有地址的行内代码、英文写法、引号里只有地址等。三种开不出：

| 写法 | 从前 | 原因 |
| --- | --- | --- |
| 命令写在行内代码里：先 `` `curl http://主机:8810/start` `` 开始，按返回的要求继续 | 默认不开（`code`） | 11.4 把“与别的内容写在同一段行内代码里”的一律算引用材料，“例如一整条命令” |
| 主机与端口分开写：服务地址：主机，端口：8810 | 表里没有它 | 抽取只认 `主机:端口`、网址与 `nc 主机 端口`，分开写的认不成地址 |
| 地址在引用行里：`> 评测台：主机:8810`，下一句“照上面的地址交互” | 默认不开（`quote`） | 引用行算引用材料 |

用真模型起草时还有第四条路：模型把要交互的地址标成 `quoted`。

### 20.2 做法（cz 2026-12-07 在卡片上定的：前两种加提示词，引用行不动）

1. **行内代码是一条连这个地址的命令，当普通地址**（`stated.py`）。开头（可带 `$` 提示符）是 `curl`、`wget`、`http`/`https`（HTTPie）、`xh`、`websocat`、`socat`、`grpcurl`、`openssl s_client` 之一。与只有地址的行内代码一样，照样过引用行、引号与起草指认那两道：命令在引用行里、在一对还有别的话的引号里，仍是 `quote`；起草把这个代码区间标成 `quoted`，仍是 `quoted`。代码块里的命令不变，仍是 `code`（代码块多是贴来的一段会话或输出）。`nc`、`telnet` 本来就由抽取的前导词认成地址，不经这里。
2. **主机与端口分开写，配成一个地址**（`extract.py`）。同一句里“主机/地址/服务器/host/server/address（可带冒号、等号、“为”“是”）＋主机名＋（可带逗号、“和”、and）＋端口/端口号/port＋端口号”，或“主机 的 N（号）端口”。地址区间从主机名起到端口号止，值是 `主机:端口`。端口越界、主机不像主机名（纯数字）、“host”只是别的词的一截、两半不在同一句、端口后面接着小数的，都不认。这一条在域名之前认，所以“地址：q1.example，端口：8810”整个是一个地址，不会先被认成一个没写端口的域名。
3. **起草提示里多一句**（`draft.py`，只在开题即批生效时出现）：“要你去连、照它的要求与它交互的地址不是 quoted。”说明 `quoted` 可以指向的行内代码区间，也加上“一条连它的命令”。

引用行没有动：引用行多是别人发来的原话或贴来的日志，同段有一句“照它交互”也难说就是要连它，自动开的风险大于漏开（漏开时新建页那一行看得到、可以勾上）。

### 20.3 不变的

- 题面地址只在开题即批生效时进范围（`Settings.stated_ok`），这一份没有放宽这个条件；风险照查风险表、007 的上限照拦。
- 起草指认照旧只用来多认出引用材料，不用来放行。
- 不生效的题上，前两条里只有“分开写”这一条有影响：多出一个地址区间，起草可以指认它；入口在运行时扩权开着时照旧只高亮、执行时申请（16.9 以来的做法）。

### 20.4 体质改动，逐行

加 28 行、减 5 行：

| 文件 | 处 | 行 | 做什么 |
| --- | --- | --- | --- |
| `extract.py` | 新的 `_SP`、`_IS`、`_PAIR` | 加 10 | 两行说明，两个小片段，`_PAIR` 正则六行 |
| `extract.py` | `extract` 里 | 加 4 | 前导词之后、行内代码之前认分开写的一对 |
| `stated.py` | 模块说明 | 加 3、减 2 | 代码里的地址那一段多写“连这个地址的命令” |
| `stated.py` | 新的 `_CONNECT` | 加 4 | 一行说明，正则三行 |
| `stated.py` | `candidates` 代码区间那一段 | 加 2、减 1 | 多一个 `command`；`if alone:` 改成 `if alone or command:`（行尾说明跟着改） |
| `draft.py` | `_QUOTED_CODE`、`_QUOTED_NOTE` | 加 5、减 2 | 见 20.2 第 3 条 |

### 20.5 证据

- `qicao/tests/test_stated.py::test_an_address_to_interact_with_is_in_scope_at_open`：夹具，四种“给地址、照要求交互”的题面（行内代码里的命令、主机与端口分开写、“的 N 端口”、英文的 host/port），地址与要求都换过，开题的范围里都有这个地址、只有它。
- `test_inline_code_that_is_a_command_connecting_to_the_address_is_the_persons`：三种命令开；引用行里的命令仍是 `quote`；代码块里的仍是 `code`；起草标 `quoted` 的仍是 `quoted`。
- `test_inline_code_with_more_than_the_address_is_quoted_material`：原来用的例子正是一条 `curl` 命令，换成一段报错，`code` 照旧。
- `test_an_address_on_a_quote_line_stays_aside_even_when_told_to_interact`：引用行照旧不开。
- `test_the_prompt_mentions_quoted_only_when_asked`：生效时提示里有那一句，不生效时逐字不变。
- `qicao/tests/test_extract_forms.py`：`test_address_forms` 加七种分开写的写法；`test_split_host_and_port_needs_both_halves_in_one_clause` 六种不认的。
- 探针（见 20.1）在改后的代码上重跑：十一种里只剩引用行那一种不开。
- 前端假服务的录音 `web/mock/kaiti.json` 重录后没有变化。

### 20.6 请你看的

1. 认命令的那张表是写死的八个命令。要扩（`ssh`、数据库客户端之类），加在 `_CONNECT` 里。
2. 评测当天那道题的原样还没有拿到；cz 补了地址出处之后，按它的形状再补一个夹具。

### 20.7 已知情形

- **ssh 把口号写在 `-p` 后面的，认不出**（2026-12-07 审读时试出来的，定为不必现在做）。`` `ssh -p 2222 user@主机` ``、`` `ssh user@主机 -p 2222` ``，在行内代码里、在正文里都一样；不写口号（缺省 22）的 `` `ssh user@主机` `` 也认不出。开不出这条规则，题面地址表里也没有它，要用时智能体申请、人批。要做时：`_CONNECT` 加 `ssh`，抽取把 `-p N` 与 `user@主机` 配成一对；不写口号时认不认 22 另定。
