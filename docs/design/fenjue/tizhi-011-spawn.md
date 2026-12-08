# 体质修炼 011：做完模型的子任务（spawn 与带目标的求解租约）

> 上位设计：[17 执行模型重做 §8.5](./17-exec-model.md#85-子任务并行二期) 的二期 2d，[19 第三轮之后 YH4](./19-after-r3.md)；[体质修炼 006](./tizhi-006-run-to-completion.md) 的 006-16 在这里落成具体规则。
>
> 起因：第三轮评测的做完模型整轮里，一道题六道子题，会话只碰了一道，四个小时几乎全花在一个目标上，上下文越涨越慢（19 第 1.2 节 N3、N4）。19 把它定为 YH4：主循环把计划里的一项交给一个子任务，各自的上下文、各自的钱，只有主循环能交付（吞 swarm 的“每一路只带它那一块上下文”与 sapper 的“分工到子题、调度稳”）。计划（体质修炼 010）是它们共用的黑板：子任务做完写回它那一项。
>
> 按 [01 §2](./01-boundary.md)，内核（`graph/src/`）、哮天犬（`watchdog/src/`）与权能矩阵（`fenjue/…/tables.py`）是体质，按 [01 §7](./01-boundary.md#7-体质修炼不经吞噬协议) 走规格变更表。全自动授权下（cz 2026-12-07），写法按推荐定，记在这里与合并请求里。编号 `011-n` 只在本表内使用。

## 一、变更表

全部只对开题事件里带 `exec_model: "continuous"` 的开放道题生效（体质修炼 006-1），并且只在主循环提交过 `spawn` 之后才有任何不同。别的题，包括全部旧日志、严格道、练习道、班次模型的开放道，行为逐字不变。

| # | 体质项 | 变更 | 位置（代码） | 理由 | 性质 |
| --- | --- | --- | --- | --- | --- |
| 011-1 | T4 | 新事件种类 `spawn`：席位 `solve` 可提交，只收做完模型的题上本题在途的**主循环**（不带目标的求解租约）。事件体 `{lease, item, brief, usd_milli, wall_s?}`：`item` 是计划里已有的一项；`brief` 一段交代，至多 600 字；`usd_milli` 至少 50，且不超过主循环此刻分得出的数（`work.lendable`：分出去之后，主循环自己的预留里没花的至少留三分之一，已花的不超过新预留的 80%）；`wall_s` 可选，至少 60 秒、不超过题的时限。同一项同时至多一个没做完的子任务；一道题同时没做完的子任务至多 8 个。应用：`Problem.spawns` 加一条 `{id: sp_<seq>, …}`，分出去的钱**当场从主循环那条租约的预留里扣下** | `graph/…/reducer/spawn.py`（新文件）、`reducer/__init__.py`（`_who`、`KINDS`、两张分派表、`result_id`）、`state.py`；权能矩阵 `fenjue/…/tables.py` 随之多一格 | 子任务要有自己的一份钱，且不能凭空多出来：从主循环的预留里分，题里占着的总数不变 | 增 |
| 011-2 | T4 | 带目标的 `solve`：`/work`（做完模型）给每个这一轮交出去、还没领过租约、这一轮还能派（没交付、没叫停、没关）的子任务一条 `{kind: solve, target: sp_<seq>}`。`lease` 的校验：预留不超过分给它的那一份；那一份在领之前已经算在题的预留里（`budget_view.reserved` 加上还没领的份额），所以 `fits` 先把它让出来再比。一个子任务只领一次租约。主循环的“在做、正在安排、正在重试、停”（`run_state`、`_round`、`_stop_marks`）只看主循环自己的租约。子任务的租约结束时，没花完的钱（预留减这条租约记下的花费）回到在途的主循环；没有在途的主循环就回到题里 | `graph/…/work.py`（`budget_view`、`_round`、`_continuous_work`、新的子任务函数）、`reducer/lease.py`（`_v_lease`、`_a_end_lease`） | 17 §8.5：内核给带目标的 solve，司南照常领租约、预留仍与租约原子（T3 不动）；用没用完的回到题里 | 增 |
| 011-3 | T4 | 子任务能提交的：`plan` 只改交给它的那一项（`state`、`note`、`refs`），不加项、不改标题；`deliver`、`ask`、`spawn` 一律拒（`forbidden_op`）。其余（登记留档、申请访问、用量、续租与释放）照求解席位原样 | `reducer/plan.py`、`reducer/deliver.py`、`reducer/ask.py`、`reducer/spawn.py` | 17 §8.5：子任务不能交付，做完把结果写回计划项；只有主循环能交付 | 收紧（对子任务） |
| 011-4 | T4 | 状态视图：开放道题的 `goal` 里给 `spawns`（分过才给），每一项带派生的状态（`pending` 等着派、`running` 在做、`done` 写回了、`failed` 没写回就结束了、`dropped` 没派出去这一轮就过去了）、领到的租约与它记下的花费。交代标“叙述”语域。线格式加 `Spawn` | `graph/…/views.py`、`wire_schema.py`（`web/src/api/types.ts` 随之重新生成）、`contract.py`（`spawns`，适配层读） | 进度板要看得出哪一项交给了子任务、它在做还是做完了 | 增 |
| 011-5 | T3 | 哮天犬：给了时限的子任务，从领租约起用到 90% 叫它收尾写回、到点终止（原因 `wall_s`）；这一轮交付之后，在途的子任务同叫停一样：先叫收尾写回，`HALT_GRACE_S` 之后仍在就终止（原因 `delivered`）。子任务的金额软线与硬顶照每条租约原样（预留的 90% 叫收尾、到预留终止）；题的墙钟到 90% 时照旧叫全部求解会话收尾 | `watchdog/…/dog.py`（`_subtasks`、`_soft`） | 先广后深（YH5）要给子任务一段短时限；交付之后子任务再做下去没有用处 | 增 |
| 011-6 | T3 | 端点代理：在途任务令牌的预留可以改（`EndpointProxy.resize`）。主循环分出钱、子任务结束时没花完的回来，账里那条租约的预留变了，适配层在下一次工具调用时把新的值告诉代理，之后的请求按它放行。已撤销的、不认识的令牌不动 | `adapter/…/proxy.py`（`resize`） | 代理按预留放行（到预留即拒）：不跟着改，主循环分出钱之后仍能花到旧的预留，题里占着的总数就虚了；钱回来之后又会早早被拒 | 增 |

不在本表里的：司南按子任务的份额领租约、适配层的 `spawn` 与写回工具、子任务会话（自己的工作目录、提示词、收尾轮写回）、主循环在工具返回里收到“子任务做完了”的通知、交付闸在子任务在做时的说法、网页上的子任务标记，都在后面几份（被量与功法），不碰体质。011-6 随适配层那一份一起提（它是那一份里唯一碰体质的一处）。

## 二、体质修炼的三问（01 §7 第 2 条）

| 问 | 答 |
| --- | --- |
| 比现有的强制点更严在哪里 | 不放宽任何放行。钱：题里占着的总数（在途租约的预留加还没领的份额）在分出、领租约、归还三处都不增加，`fits` 照旧把关；性质测试在任意事件序列上核“已结束租约的花费 + 占着的 ≤ 题预算”。权能：子任务比主循环少三种提议（交付、求助、再分），计划只能改自己那一项。新的终止条件只多不少（子任务的时限、交付后的宽限） |
| 哪些既有路径会因此改变 | 只有做完模型的题上提交过 `spawn` 的：状态里多 `spawns`，主循环的租约预留随分出与归还变化，`/work` 多带目标的 `solve`，`budget_view.reserved` 多还没领的份额，状态视图多 `goal.spawns`。`run_state` 的“在做”改为只看主循环：没有子任务的题上两者相同 |
| 旧事件回放是否逐字节不变 | 是。旧日志里没有 `spawn` 事件，也没有带目标的 `solve` 租约：`_round` 的筛选、`budget_view` 的加项、`_a_end_lease` 的归还都不触发；视图只在有 `spawns` 时才给这一项。`graph/tests/test_exec_model.py` 钉住的状态哈希不动 |

撤回：`reducer/__init__.py` 里去掉 `spawn` 的 `_who` 那一格，使之不能再提交（`apply` 留着，已写进账的 `spawn` 事件照旧能重放）；`tables.py` 去掉那一格。已经分出去、还没领租约的子任务随下一次交付、叫停或追问作罢，钱回到题里。

## 三、证据

| # | 要证明的 | 测试 |
| --- | --- | --- |
| 011-1 | 分出一项：编号 `sp_<seq>`、事件体带主循环租约，主循环的预留当场减少，题里占着的总数不变，`/work` 给带目标的 solve | `graph/tests/test_spawn.py::test_spawn_hands_an_item_over_and_lends_from_the_main_reserve` |
| 011-1 | 机械检查：必给字段、多余字段、计划里没有的项、交代字数、份额下限与整数、时限上下限；拒了的都没落；同一项没做完时再交 `conflict_leased`；没列计划先拒 | `test_spawn_fields_are_checked_mechanically`、`test_a_spawn_needs_a_plan_item` |
| 011-1 | 分得出的数：留三分之一、已花不超过新预留的 80%，两条取小；花多了分不出 | `test_the_main_loop_keeps_a_third_of_what_it_has_left_and_stays_below_its_line` |
| 011-1 | 同时没做完的至多 8 个 | `test_open_subtasks_are_capped` |
| 011-1 | 只有做完模型的题上在途的主循环能分：子任务、人、结束了的租约、班次模型的开放道都拒 | `test_only_the_main_loop_of_a_continuous_task_spawns` |
| 011-2 | 预留不超过份额；只领一次；出错结束后主循环可以把同一项再交一次 | `test_a_subtask_is_leased_once_with_at_most_its_share` |
| 011-2 | 还没领的份额占着：主循环换届时新的主循环领不到它 | `test_pending_shares_stay_reserved_until_leased` |
| 011-2 | 子任务不改主循环的状态：换届照常派主循环，子任务出错不算主循环在重试 | `test_subtasks_do_not_change_what_the_main_loop_is_doing` |
| 011-2 | 没花完的回到在途的主循环（换届后回到新的那一个）；没有在途的主循环就回到题里 | `test_leftover_returns_to_the_main_loop_in_flight` |
| 011-2 | 交付、叫停、追问之后还没领的作罢，`/work` 不再给，状态 `dropped` | `test_after_delivery_halt_or_follow_up_unleased_subtasks_are_dropped` |
| 011-2 | 性质：任意事件序列（分出、领、花、写回、换届、交付、叫停、追问、到期）下，已结束租约的花费加占着的不超过题预算；子任务至多一条租约、目标存在；“在做”的租约是主循环的；整串重放状态哈希相同 | `test_lending_never_overcommits_the_task_on_any_event_sequence`（40 个种子） |
| 011-3 | 子任务只改自己那一项；改别的项、加项、改标题、交付、求助都拒 | `test_a_subtask_only_writes_back_its_own_item` |
| 011-4 | 没分过不给；给了带派生状态、领到的租约、花费，交代标“叙述”；合线格式 | `test_status_view_lists_spawns_and_matches_the_wire_schema` |
| 011-4 | 回放到中间的序号看到那时的子任务与主循环的预留 | `test_history_replays_to_the_same_state` |
| 011-4 | 契约给适配层的子任务清单：派生状态、领到的租约、花费 | `test_the_contract_lists_spawns_for_the_adapter` |
| 011-6 | 改预留只动在途的令牌；撤销的、不认识的不动；适配层分出钱后代理的预留跟着减、子任务的钱回来后跟着加 | `adapter/tests/test_subtask_session.py`：`test_the_proxy_reserve_follows_the_lease`、`test_the_main_loop_hands_an_item_to_a_subtask_and_cannot_deliver_before_it_writes_back`、`test_the_main_loop_hears_once_when_a_subtask_writes_back_and_the_money_comes_back` |
| 011-5 | 给了时限的子任务 90% 叫收尾、到点终止，主循环不受影响；没给时限的跟题的墙钟走；交付后先叫收尾、宽限期后终止 | `watchdog/tests/test_exec_model_dog.py`：`test_a_subtask_with_a_time_box_is_told_to_wrap_up_and_then_stopped`、`test_a_subtask_without_a_time_box_follows_the_task_wall`、`test_after_delivery_subtasks_are_told_to_wrap_up_and_stopped_after_the_grace` |
| 权能矩阵 | 求解席位多一格 `spawn`，与 `_who` 逐格一致；每种事件都有提交者 | `tests/fenjue/test_tables.py`（不改，照旧过） |
| 护栏 | 坏提议体只得拒绝码，不抛内核异常（`spawn` 加进样本） | `graph/tests/test_malformed.py` |
| 回归 | 旧日志逐字节回放；做完模型的 I-run 性质测试照旧过 | `graph/tests/test_exec_model.py`（不改） |

## 四、体质改动行数

内核那一份加 305 行、减 4 行；适配层那一份的 011-6 加 8 行：

| 文件 | 改动 |
| --- | --- |
| `graph/src/paoding_graph/reducer/spawn.py`（新） | +84：校验与应用 |
| `graph/src/paoding_graph/work.py` | +86 −2：子任务函数（主循环与子任务的租约、份额、状态、分得出的数）、`budget_view` 加还没领的份额、`_round` 只看主循环、`_continuous_work` 给带目标的 solve |
| `graph/src/paoding_graph/reducer/lease.py` | +12：子任务租约的预留核对、结束时归还 |
| `graph/src/paoding_graph/reducer/plan.py` | +7：子任务只改自己那一项 |
| `graph/src/paoding_graph/reducer/deliver.py`、`ask.py` | 各 +2：子任务不交付、不求助 |
| `graph/src/paoding_graph/reducer/__init__.py` | +8 −1：`_who` 一格、`KINDS`、两张分派表、`result_id`、导入 |
| `graph/src/paoding_graph/state.py` | +2：`Problem.spawns` |
| `graph/src/paoding_graph/contract.py` | +13：`spawns`（适配层经契约读子任务与派生状态，不 import `work`） |
| `graph/src/paoding_graph/views.py` | +30：`_spawn`、`goal.spawns`、语域表一行 |
| `graph/src/paoding_graph/wire_schema.py` | +27：`Spawn`、`goal.spawns` |
| `watchdog/src/paoding_watchdog/dog.py` | +31：`_subtasks`、`_soft` |
| `fenjue/src/paoding_fenjue/tables.py` | +1 −1：求解席位多 `spawn` |
| `adapter/src/paoding_adapter/proxy.py` | +8：`resize`（011-6，适配层那一份） |

## 五、裁决

全自动授权（cz 2026-12-07 11:02Z）下按推荐定：

- **钱从主循环的预留里分，当场扣下，结束时归还。** 主循环领租约时按“余额”预留了题里剩下的全部（h2.sinan 的 `remainder`），子任务要有自己的预留就只能从它那里分。分出去的钱在子任务领租约之前也占着（算进 `budget_view.reserved`），领租约时挪到那条租约上；子任务结束时没花完的回到在途的主循环，主循环因此不会在题里还有钱时先撞上自己的收尾线（第三轮“交付即停”的老问题）。另一种做法是给主循环一个动态的“可用额”（预留减去借出），要改代理、哮天犬与处境三处的分母，账里也看不出是谁借了多少；不取。
- **主循环分得出的数有两条下限。** 自己没花的至少留三分之一（还要协调、核对、交付），已花的不超过新预留的 80%（不然一分出去就越过 90% 的收尾线，当场被叫收尾）。数是写死的常数，与收尾保留同一类；要调就再走一次体质修炼。
- **一个子任务只领一次租约。** 出错、过期、花完都算结束，状态 `failed`，由主循环决定要不要把同一项再交一次（重新给一份钱）。内核自动重试会让钱的去向不清楚，也会让一个坏交代反复烧钱。
- **子任务只改自己那一项、不改标题。** 标题是主循环列计划时定的；子任务对它那一项的结论写在 `note` 与 `refs`。要拆细是主循环的事。
- **子任务不求助。** 缺人才能给的东西时，子任务把那一项标“卡住”并写清缺什么、结束；主循环收到通知后决定要不要 `ask`。人面对的求助只有一个来源，进度板上也只有一处要人回答。
- **交付之后子任务同叫停一样收。** 交付是这一轮的终点；子任务先得到一次写回的机会（进度板上那一项有结论），宽限期后终止。还没领租约的直接作罢。
- **主循环的状态只看主循环。** 子任务在做时主循环可以换届（出错、续不上），`/work` 照常再派主循环；子任务出错不让任务显示成“正在重试”。
- **代理的预留跟着账走，由适配层在每次工具调用时同步。** 另一种做法是代理自己订阅事件账里的预留变化；代理今天只读启动时给的预留、不读账，为一处变化加一条读账的路不值得。分出时在 `spawn` 那次工具调用里当场同步；归还要等主循环的下一次工具调用，之间按较小的旧预留放行，只会偏紧、不会多放。
- **同一项一次一个、一题至多 8 个没做完的。** 并发的上限仍是司南的 `max_sessions`（缺省 3，含主循环与复核）；8 是账里的护栏，挡住一次把几十项全交出去、钱被份额锁死。
