# 体质修炼 007：班次模型的开放道题，开题时拒高于会话上限的规则

> 起因是 cz 2026-12-06 的真机对照，见[对照准备文档](./17-exec-model-compare-prep.md) §3.4“手写批次的坑”。一道班次模型的开放道题，开题批次是手写的，中继那一行写成了 r2。这道题的求解会话只编 r1 及以下的规则，于是：
>
> - 智能体申请那个地址，拿到“已批准”，却连不上；
> - 连不上就再申请，空转。
>
> 回话那一侧已经改成只给一个结论“开不了”，并写明要人做什么（#228）。这一份管源头。cz 2026-12-06 在决策卡上选了“开题时拦、扩权卡写明”，同日收下单开 007。按 [01 §7](./01-boundary.md#7-体质修炼不经吞噬协议)，逐条可否决，由 cz 裁决。

## 〇、与 006 各管什么

两份按开题事件里的同一个字段 `exec_model` 分题，**互不覆盖**：

| 题 | 归谁 | 会话的风险上限 |
| --- | --- | --- |
| 开放道，开题事件带 `exec_model: "continuous"`（做到做完为止） | [006](./tizhi-006-run-to-completion.md)：006 开头写明，它的每一条只对这种题生效 | 没有题级上限。人批过的规则一律编入（006-9），r2 也开 |
| 开放道，开题事件不带 `exec_model`（班次模型） | **007**（这一份） | r1（出处见下） |
| 严格道，含练习道 | 两份都不管 | 随所服务 Intent 的风险。练习道另有信封，见下 |

- 007 的两条在做完模型的题上不起作用：`open_ceiling` 给 None，开题不查，扩权卡上没有 `ceiling`。
- 006 的放宽在班次模型的题上也不起作用：006-9 的“批了就开”只认带 `exec_model` 的题。
- 一道题开出来时归哪一份就定了。`exec_model` 由图服务按设置 `lanes.exec_model` 在开题时抄入，在途的题不随设置改变。

**上限 r1 的出处。** 班次模型的求解会话只编 r1 及以下的规则，标 r2 的不编入。

- 设计：[17 §2.2](./17-exec-model.md) 墙表的 Q7：“风险表未命中按 r2，求解会话上限 r1，r2 不编入……人批了也不开，除非事先在风险表里登记”。来历是开放道设计（`docs/design/open-lane/` §3.2 与 §9 的“出站与高风险执行仍逐次审批”）：r2 要逐次批准，求解会话没有逐次批准这一步，所以不编入。
- 代码：适配层 `solve_reach`（17 写它时叫 `solve_ceiling`）。复核会话（verify）与求解会话同一个上限。
- 这一份把这个数提成内核常量 `work.OPEN_SHIFT_CEILING`。开题时拦的那一档与适配层编授权的那一档从此是同一个数，改一处两边一起变。

**练习道。** 练习道（`origin.draft.lane = practice`）是严格道，上限不是 r1，007 不另加一道拦：

- 它的上限是练习道信封的 `allow.max_risk`。现行值是 **r0**，见 `qicao/src/paoding_qicao/kaiti.d/practice.yaml`，设计在 `docs/design/kaiti/` §4.4。
- 开题时已经由信封逐条核对，高于它的规则整单拒（`forbidden_op`，“练习道信封不许：……”，内核增量 13）。
- 信封之内的规则都不高于 r0，任何会话都编得进，不会出现“写进来也连不上”。
- 运行时申请高于信封的，不自动批，出卡由人决定。批下来的规则在严格道上随 r1、r2 的 Intent 逐次审批后编入，也不是“永远连不上”。
- 所以练习道的扩权卡上也没有 `ceiling`。测试见第三节。

## 一、变更表

| # | 体质项 | 变更 | 位置（代码） | 理由 |
| --- | --- | --- | --- | --- |
| 007-1 | T2 | 班次模型的开放道题开题时，范围里风险高于会话上限的规则拒，回 `schema_error`。这类题指 `accept: open`、开题时没抄入 `exec_model`；上限是 `OPEN_SHIFT_CEILING`，即 r1。拒绝的话写明三件事：这道题的会话只开 r1 及以下；写成 r1 或走起草按风险表定档；非用 r2 不可，就在设置里换成做到做完为止再开。所有资源都查，不只 net，因为会话编授权时对每一条规则用的是同一个上限。做完模型的题、严格道的题照旧收。 | `graph/…/work.py`（`OPEN_SHIFT_CEILING`、`open_ceiling`）；`reducer/common.py`（`open_scope_fault`、`ceiling_fault`）；`reducer/problem.py`；`contract.py`（导出这两个名字） | 这类规则写进范围，在这道题里永远连不上，题却开得出来。人当场看不到，要等到会话里空转才知道 |
| 007-2 | T2（只展示） | 扩权卡的展示多一个可缺的 `ceiling` 字段：班次模型的开放道题上是 r1，别的题不出现。批准照旧可以，内核不拦。 | `graph/…/views.py`（`card` 的 scope 一支）、`wire_schema.py`（`ScopeDisplay`） | 运行时申请的地址在风险表里没有时按 r2，人在卡上只可上调、不能下调。这样的申请批了也连不上，卡上要照实写明，人可以据此拒掉，或者去风险表里登记 |

不在本表里的，同一份合并请求一并改了：

- **适配层。** `solve_reach` 的班次模型上限改用内核的同一个常量 `OPEN_SHIFT_CEILING`，值不变。内核开题时拒的那一档与会话实际编授权的那一档，从此是同一个数。
- **pd。** `pd scope list/grant` 打出的扩权卡上，高于上限的那条写明“批了也连不上；要用它，在风险表里给它登记 r1 后新开任务”。有 r1 及以下的规则时，再写一句“批准时风险上调到 r1 以上就连不上”。
- **网页。**
  - 扩权卡的决定处写明同样的话。风险表里没有它时，附上“在设置的风险表里给它登记一行 r1”。
  - 风险下拉里，高于上限的选项标“这个任务里连不上”。
  - 假后端按同一规则给 `ceiling`。假后端的开题不加这道拒：它只收题面，`web/mock/kaiti.json` 里录的起草结果有带 r2 的开放道批次，不在本份里重录。

## 二、体质修炼的三问（01 §7 第 2 条）

| 问 | 答 |
| --- | --- |
| 比现有的强制点更严在哪里 | 开题多拒一类规则：班次模型的开放道题上，风险高于会话上限、写进来也编不进沙箱的规则。原来这类题开得出来，规则留在范围里永远不生效。007-2 只多一个展示字段，不改任何决定 |
| 哪些既有路径会因此被拒 | 只有手写的开题批次：`pd problem open` 或直接调接口，而且同时满足三个条件。<br>① 开放道；<br>② 部署是班次模型，即 `lanes.exec_model` 没设成 continuous；<br>③ 范围里有 r2 的规则。<br>以下几条路径都不受影响：<br>• 起草出来的批次不会碰到：班次模型的开放道题起草时零出站，题面地址进范围（006-7）只在做完模型的题上开；<br>• 严格道、做完模型的题照旧收；<br>• 运行时申请、扩权卡上的批准照旧，007-2 只是写明 |
| 旧事件回放是否逐字节不变 | 是。这一道检查只在 `validate`，`apply` 不看，`open_problem` 的事件体形状也不变。改之前已经开出来的那种题，比如 12-06 的那一道，日志照旧回放，题照旧在。冻结的黄金日志里没有这种开题，照旧逐字节回放 |

撤回：删掉 `open_scope_fault` 里的 `ceiling_fault` 那一项，再删掉 `views.card` 里的 `ceiling` 那一行。事件与状态都不留痕迹。

## 三、证据

| # | 要证明的 | 测试 |
| --- | --- | --- |
| 007-1 | 班次模型的开放道题：net 写 r2 拒，工作区写 r2 也拒，回话写明上限与怎么写；写 r1 开得出来 | `graph/tests/test_open_ceiling.py::test_a_shift_model_open_task_refuses_a_rule_above_the_session_ceiling_at_open` |
| 007-1 | 做完模型的题、严格道的题，写 r2 照旧开得出来 | `test_the_ceiling_is_only_for_the_shift_model_open_lane` |
| 007-1 | 练习道归信封管：高于 `allow.max_risk` 的照旧由信封拒（`forbidden_op`），回话里没有 007 的那句；信封内的开得出来，没有题级上限 | `test_the_practice_lane_keeps_the_ceiling_of_its_envelope` |
| 007-1 | 改之前已经开出的那种题，事件照旧 apply，题照旧在 | `test_an_old_log_with_such_a_rule_still_applies_unchanged` |
| 007-2 | 扩权卡展示带 `ceiling: r1`，批准照旧可以，形状过 `ScopeDisplay`；做完模型的题没有这一项 | `test_the_scope_card_names_the_ceiling_and_approving_above_it_is_still_allowed` |
| 适配层 | 班次模型的求解会话上限仍是 r1，现在取自同一个常量 | `adapter/tests/test_request_access.py::test_what_a_session_without_an_intent_may_reach`（不改，照旧过） |
| 适配层 | 批下来的 r2 地址，吞噬的 `fetch` 照旧不下载。这条测试原来开题时直写 r2，正是 007-1 拒的那种；改成运行时申请、人批准时在卡上上调到 r2（这条路照旧可以），测的东西不变 | `adapter/tests/test_tunshi_tools.py::test_an_approved_address_above_the_sessions_risk_ceiling_is_not_fetched`（测试架 `decide` 加可选 `risk`） |
| pd | 卡上写明连不上、风险表里登记 r1；上调的那一句；做完模型的题没有 | `pd/tests/test_pd.py::test_scope_card_says_a_rule_above_the_session_ceiling_cannot_connect` |
| 网页 | 两种写法：r2 的申请，和上调到 r2；选项标注；批准照旧；做完模型的任务没有这一句 | `web/tests/ceiling.test.tsx` |

## 四、体质改动行数

加 50 行、减 5 行。全在 `graph/src/` 的 6 个文件里：

| 文件 | 改动 |
| --- | --- |
| `reducer/common.py` | 加 27：`open_scope_fault` 把开题时范围的三道检查收在一处，`ceiling_fault` 是新的那一道 |
| `work.py` | 加 12 |
| `wire_schema.py` | 加 5 |
| `reducer/problem.py` | 加 2 减 5：三道检查改为调一次 `open_scope_fault`。这个文件原来 500 行，正好在 reducer 子模块的行数线上 |
| `contract.py` | 加 2 |
| `views.py` | 加 2 |

## 五、裁决

- 方向：cz 2026-12-06 选定“开题时拦、扩权卡写明”。
- 分篇：cz 2026-12-06 收下单开 007，带两个条件，都已补上：
  - 开头写明与 006 各管什么、互不覆盖（第〇节）；
  - 设计文档的目录挂上 007，写明上限的出处与练习道的处理（第〇节）。
- 007-1、007-2 的写法待 cz 审。
