# 体质修炼 010：做完模型的计划进账（plan 事件与视图）

> 上位设计：[17 执行模型重做 §9.2](./17-exec-model.md#92-plan-工具二期) 的二期 2a，[19 第三轮之后 YH3](./19-after-r3.md)。
>
> 起因：第三轮评测的做完模型整轮里，求解会话把计划写在工作区的 `PLAN.md`。人看不到它在做哪一项、哪一项卡住了（17 的第一条意见“看不到它在做哪一题”到二期还没解决）；会话换了之后只能读文件接着做，压缩接续与子任务（17 的 2c、2d）也没有可以指向的“计划项”。19 把它定为 YH3：计划是这道题的黑板（吞 bb 的共享黑板），主循环与以后的子任务都读它、写它，写入进账，人看得见。
>
> 按 [01 §2](./01-boundary.md)，内核（`graph/src/`）与权能矩阵（`fenjue/…/tables.py`）是体质，按 [01 §7](./01-boundary.md#7-体质修炼不经吞噬协议) 走规格变更表。全自动授权下（cz 2026-12-07），写法按推荐定，记在这里与合并请求里。编号 `010-n` 只在本表内使用。

## 一、变更表

两条都只对开题事件里带 `exec_model: "continuous"` 的开放道题生效（体质修炼 006-1）。别的题，包括全部旧日志、严格道、练习道、班次模型的开放道，行为逐字不变。

| # | 体质项 | 变更 | 位置（代码） | 理由 | 性质 |
| --- | --- | --- | --- | --- | --- |
| 010-1 | T4 | 新事件种类 `plan`：席位 `solve` 可提交，只收做完模型的题上本题在途的求解租约。事件体 `{lease, items}`：`items` 是 1 到 64 项，不带 `id` 的是新项（`title`、`state` 必给，`note`、`refs` 可缺），带 `id` 的改那一项（给了哪几样改哪几样，至少一样）。新项的编号由 `validate` 按次序给（1、2、3…）写进事件体，重放不靠推算。状态四种：`todo`、`doing`、`done`、`stuck`。`title` 一行、至多 200 字；`note` 一句话、至多 200 字；`refs` 至多 16 个、不重复、存在且属于本题、类别是 exec、input 或 knowledge（与交付的主张同一张表）。一道题的计划至多 64 项；没有删除。`Problem.plan` 存当前的计划，每一项带最后一次更新的 `seq`、`ts`、`lease`。计划不进等级、消费门与画像，不影响 `/work`、`run_state` 与终态 | `graph/…/reducer/plan.py`（新文件）、`reducer/__init__.py`（`_who` 与分派）、`state.py`；权能矩阵 `fenjue/…/tables.py` 随之多一格 | 计划要在账里，人才看得见每一项、按序号回放得到“什么时候标成卡住的”；压缩接续与子任务要有可以指向的计划项 | 增 |
| 010-2 | T4 | 状态视图：开放道题的 `goal` 里给 `plan`（列过计划才给）。每一项的 `title` 与 `note` 标“叙述”语域（会话写的），`refs` 只给编号与类别。线格式加 `PlanItem` | `graph/…/views.py`、`wire_schema.py`（`web/src/api/types.ts` 随之重新生成） | 进度板（17 §9.3，2b）的数据只从内核视图读，不读工作区的文件 | 增 |

不在本表里的：适配层的 `plan` 工具、提示词从 `PLAN.md` 换成这个工具、“连续 20 次工具调用没更新计划”的提醒（只提醒）、网页的进度板，都在后面几份（被量与功法），不碰体质。

## 二、体质修炼的三问（01 §7 第 2 条）

| 问 | 答 |
| --- | --- |
| 比现有的强制点更严在哪里 | 不放宽任何放行：多了一种只有求解席位能交的提议，内容是会话写的叙述，不进等级、不当依据、不影响派工与终态。引用的留档与交付的主张同一套检查（存在、属于本题、类别可采信） |
| 哪些既有路径会因此改变 | 只有做完模型的题上提交了 `plan` 的：状态里多一个 `plan`，状态视图多一个 `goal.plan`。没有提交过的题，状态与视图逐字节不变 |
| 旧事件回放是否逐字节不变 | 是。旧日志里没有 `plan` 事件，`apply` 不会写 `Problem.plan`；视图只在有计划时才给这一项。`graph/tests/test_exec_model.py` 钉住的状态哈希不动 |

撤回：`reducer/__init__.py` 里去掉 `plan` 的三处（`_who`、`KINDS`、分派），`tables.py` 去掉那一格；之前写进账的 `plan` 事件重放时会报未知事件，所以撤回之前要先确认部署上没有提交过它的题（或者只去掉 `_who` 那一处，使之不能再提交，`apply` 留着照旧能重放）。

## 三、证据

| # | 要证明的 | 测试 |
| --- | --- | --- |
| 010-1 | 新项按次序编号、编号写进事件体；每项带最后一次更新的 seq、ts、租约；再加的项接着编 | `graph/tests/test_plan.py::test_new_items_are_numbered_in_order_and_written_into_the_event` |
| 010-1 | 改一项只改给了的字段、只动提到的项；一句话可清空；同一次里改旧项、加新项 | `test_an_update_changes_only_the_fields_it_gives_and_only_its_items` |
| 010-1 | 机械检查：至少一项、新项要 title 与 state、状态只有四种、一行、字数、多余字段、编号存在且是整数、改项至少一样、一次里一项只出现一次、引用存在、属于本题、类别可采信；拒了的都没落 | `test_plan_fields_are_checked_mechanically` |
| 010-1 | 一次至多 64 项、一道题至多 64 项，满了照样能改 | `test_a_plan_is_capped` |
| 010-1 | 只有做完模型的题上在途的求解会话能交：人、复核席位、租约结束后、班次模型的开放道、严格道都拒 | `test_plan_is_only_for_the_in_flight_solver_of_a_continuous_task`、`test_strict_tasks_never_see_the_op` |
| 010-1 | 不影响派工、`run_state` 与终态 | `test_a_plan_does_not_change_dispatch_run_state_or_the_outcome` |
| 010-1 | 追问开下一轮，计划还在；下一个会话接着改 | `test_the_plan_carries_over_to_the_next_round_and_the_next_session` |
| 010-1、010-2 | 历次更新在账里：整串重放状态哈希相同；回放到中间的序号看到那时的计划 | `test_history_is_in_the_log_and_replays` |
| 010-2 | 没列过计划不给；列了之后给，标“叙述”，依据带类别；状态视图合线格式 | `test_status_view_carries_the_plan_and_matches_the_wire_schema` |
| 权能矩阵 | 求解席位多一格 `plan`，与 `_who` 逐格一致；每种事件都有提交者 | `tests/fenjue/test_tables.py`（不改，照旧过） |
| 护栏 | 坏提议体只得拒绝码，不抛内核异常（`plan` 加进样本） | `graph/tests/test_malformed.py` |
| 回归 | 旧日志逐字节回放 | `graph/tests/test_exec_model.py::test_tasks_without_the_field_replay_to_the_same_bytes`（不改，照旧过） |

## 四、体质改动行数

加 171 行、减 3 行：

| 文件 | 改动 |
| --- | --- |
| `graph/src/paoding_graph/reducer/plan.py`（新） | +108：校验与应用 |
| `graph/src/paoding_graph/reducer/__init__.py` | +23 −2：`_who` 一格、`KINDS`、两张分派表、导入改成多行 |
| `graph/src/paoding_graph/state.py` | +2：`Problem.plan` |
| `graph/src/paoding_graph/views.py` | +18：`_plan_item`、`goal.plan`、语域表一行 |
| `graph/src/paoding_graph/wire_schema.py` | +18：`PlanItem`、`goal.plan` |
| `fenjue/src/paoding_fenjue/tables.py` | +2 −1：求解席位多 `plan` |

## 五、裁决

全自动授权（cz 2026-12-07 11:02Z）下按推荐定：

- **编号用整数、由内核给。** 17 §9.2 写“新项不填，由系统给”。整数对人（“第 3 项”）与模型都最好说；写进事件体，重放不依赖状态推算。
- **没有删除。** 不做了的项标 done 或 stuck 并写一句，进度板照样看得清，历史也不断。删除会让“第 n 项”的编号在回放里变义。
- **一次提交可以改多项、加多项。** 模型开工时一次列出整份计划是常态；逐项提交只会多出几十条事件。
- **引用只收能当依据的类别。** 计划不是证据，但“支撑这句话的留档”要能点开看到执行输出；authored 类（会话自己写的）不收，与交付的主张同一张表，YH6 要求的“验证那次执行的留档编号写进计划那一项”就落在这里。
- **计划不影响派工。** 卡住的项也不让 `/work` 停：卡住了先换路（17 §5.2），要人时用 `ask`。
