# 体质修炼 015：钱池的子任务（spawn 不带份额，钱在领租约时从题里定）

> 上位设计：[26 一美元一场 §3.6 QY6 多题并行](./26-one-dollar.md#36-qy6-多题并行v02-加cz-2026-12-11-的要求)；改的是 [体质修炼 011](./tizhi-011-spawn.md) 的记账那一处。
>
> 起因：cz 2026-12-11 要焚决“自主选择线程数量来多题同时做”。子任务（011）在 r5 判输，原因不在并行本身，而在记账：分出去的钱当场从主循环的预留里扣下，交付闸与哮天犬的收尾线都以主循环自己的预留作分母，于是开题不久就过线、交了部分完成，整题停下（23 第 5.1 节）。这一份让 spawn 可以不带份额：分的时候不动主循环、不占题的预留；钱在司南领子任务租约的那一刻按题的钱池定，内核照常用 `fits` 把关。
>
> 按 [01 §2](./01-boundary.md)，内核（`graph/src/`）是体质，按 [01 §7](./01-boundary.md#7-体质修炼不经吞噬协议) 走规格变更表。全自动授权下（cz 2026-12-07），写法按推荐定，记在这里与合并请求里。编号 `015-n` 只在本表内使用。

## 一、变更表

只在 spawn 的事件体里**没有** `usd_milli` 时有任何不同。旧日志里的 spawn 全都带份额，回放逐字节不变。

| # | 体质项 | 变更 | 位置（代码） | 理由 | 性质 |
| --- | --- | --- | --- | --- | --- |
| 015-1 | T4 | `spawn` 的 `usd_milli` 改为可选。不给的是**钱池的子任务**：不查主循环分得出的数（`work.lendable`），事件体里不写份额，应用时主循环的预留不动。其余校验照旧：席位、做完模型、在途的主循环、计划项存在、交代字数、同一项没有没做完的子任务、同时没做完的至多 8 个、`wall_s` 上下限。给了份额的照 011 原样（至少 50、不超过分得出的数、当场扣下） | `reducer/spawn.py` | 子任务的钱不再压在主循环的预留上：主循环的收尾线只量它自己花的 | 放宽（份额变可选），见第二节 |
| 015-2 | T4 | 钱池的子任务还没领租约时不占题的预留（`budget_view.reserved` 只加带份额的）。领它的租约时，预留不受份额管，照常由 `fits` 比题里剩下的（已花 + 在途预留 + 这一份 ≤ 上限） | `work.py`（`budget_view`）、`reducer/lease.py`（`_v_lease`） | 分多少由司南按钱池定（焚决 26 QY6：钱池按等着派的件数平分、有上限）；内核只守总数 | 改 |
| 015-3 | T4 | 钱池的子任务的租约结束时，没花完的随租约的预留一起回到题里，**不回**在途的主循环 | `reducer/lease.py`（`_a_end_lease`） | 钱本来就不是主循环借出去的；回到题里，下一个子任务或领头的按钱池再分 | 改 |
| 015-4 | — | 状态视图与线格式：`Spawn.usd_milli` 改为可选（钱池的子任务没有）。网页上写“从钱池领” | `views.py`、`wire_schema.py`、`state.py` 的注释；`web/src/api/types.ts` 重新生成；`web/src/ui/TaskLog.tsx`、`PlanBoard.tsx` | 视图如实：没有份额就不编一个 0 | 改 |

不在本表里的（被量与功法，不碰体质）：司南按钱池分份额、同时至多几个、子任务在做时不叫领头的（`sinan/…/loop.py`，h2.sinan@7 的 `parallel`）；领头的 `spawn` 交件（件名记成计划项）、交付闸、子任务会话的简报与处境、写回认近义的状态（`adapter/…`，h3.base@7、h1.solo@10）。

## 二、体质修炼的三问（01 §7 第 2 条）

| 问 | 答 |
| --- | --- |
| 比现有的强制点更严在哪里 | 钱的总数不放宽：题里占着的（在途租约的预留 + 还没领的带份额的子任务）加已花，在分出、领租约、归还三处都不超过上限，`fits` 照旧把关；性质测试（`test_lending_never_overcommits_the_task_on_any_event_sequence`，40 个种子）的随机序列里四成的 spawn 改成钱池的、领租约时随机给大小预留（大的被拒），不等式照旧成立。放宽的只有“主循环分得出的数”这一条机械下限：钱池的子任务根本不从主循环分，这条下限对它无从说起。席位、权能、交付与求助的限制一处不变 |
| 哪些既有路径会因此改变 | 只有不带 `usd_milli` 的 spawn：此前它被拒（`schema_error`），现在收下。带份额的 spawn、全部旧日志、别的题，行为逐字不变 |
| 旧事件回放是否逐字节不变 | 是。旧日志里的 spawn 都带份额：`_a_spawn` 照扣、`budget_view` 照加、`_v_lease` 照比份额、`_a_end_lease` 照还主循环。`graph/tests/test_exec_model.py` 钉住的状态哈希不动 |

撤回：`_v_spawn` 里把 `usd_milli` 改回必给，钱池的子任务就不能再分；已写进账的照旧能重放（应用与视图都按“有没有份额”分支）。

## 三、证据

| # | 要证明的 | 测试 |
| --- | --- | --- |
| 015-1、015-2 | 不带份额的 spawn：主循环的预留不动、题的预留不变、`/work` 给带目标的 solve；领租约时超过题里剩下的拒 `over_budget`，否则收下、预留算进题里；视图里没有 `usd_milli` | `graph/tests/test_spawn.py::test_a_pooled_spawn_takes_nothing_from_the_main_loop_and_is_paid_from_the_task_when_leased` |
| 015-3 | 钱池的子任务结束：主循环的预留不变，题的预留减去那条租约的预留 | `test_a_pooled_subtask_gives_its_leftover_back_to_the_task_not_the_main_loop` |
| 015-1 | 其余校验照旧：缺交代、计划里没有的项、给了份额却不到 50、同一项没做完再交 | `test_a_pooled_spawn_is_checked_like_any_other`；`test_spawn_fields_are_checked_mechanically` 里原来“usd_milli 必给”那一格改成“brief 必给” |
| 性质 | 随机序列里混进钱池的子任务，已结束租约的花费加占着的不超过题预算；整串重放状态哈希相同 | `test_lending_never_overcommits_the_task_on_any_event_sequence`（40 个种子） |
| 015-4 | 线格式与真应答一致；前端类型是生成物 | `graph/tests/test_wire_schema.py`（`gen-types.py` 比对） |
| 回归 | 011 的全部测试、旧日志回放 | `graph/tests/test_spawn.py` 其余各条、`test_exec_model.py`（不改） |

## 四、体质改动行数

内核加 30 行、减 13 行：

| 文件 | 改动 |
| --- | --- |
| `graph/src/paoding_graph/reducer/spawn.py` | +13 −5：`usd_milli` 可选、钱池的不查分得出的数、应用时不扣主循环 |
| `graph/src/paoding_graph/reducer/lease.py` | +8 −4：领钱池子任务的租约不比份额；结束时不还主循环 |
| `graph/src/paoding_graph/work.py` | +2 −1：`budget_view` 只加带份额的 |
| `graph/src/paoding_graph/views.py` | +1 −1：`usd_milli` 有才给 |
| `graph/src/paoding_graph/wire_schema.py` | +3 −1：`Spawn.usd_milli` 挪到可选 |
| `graph/src/paoding_graph/state.py` | +3 −1：注释 |

## 五、裁决

全自动授权（cz 2026-12-07 11:02Z）下按推荐定：

- **份额在领租约时定，不在分的时候定。** 分的时候领头的不知道钱池此刻还剩多少、别的件什么时候回钱；司南在派的那一刻看得到。份额的算法（钱池按等着派的件数平分、至多 `share_cap`、不到 50 不派）是编排的事，放在司南与适配层共用的纯函数里（`adapter/…/pool.py`），不进内核。
- **钱池的子任务不占题的预留，直到领租约。** 另一种做法是分的时候先按平分占一份；但份额的大小取决于之后有几件等着、有几件回了钱，先占的数多半不对，还会让“等着派”的件锁住钱。内核只守总数，`fits` 足够。
- **不回主循环。** 钱池的子任务与主循环没有借贷关系；回到题里，谁下一个领租约谁按钱池分。主循环（领头的）的预留只够安排与收尾（h2.sinan@7 的 `lead_milli`），不会因为子任务回钱而变大。
- **同一个事件种类，用“有没有份额”分支，不另起一个种类。** 两种子任务在 `/work`、租约、状态、哮天犬、视图上的形状完全一样，只差钱从哪来；另起一个种类要把权能矩阵、分派表、视图都再写一遍。
