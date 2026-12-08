# 体质修炼 013：无人值守的题不停下等人

> 设计 [19 YH11](./19-after-r3.md#yh11-无人值守的题不停下等人)。第四轮评测里，做完模型的求解会话连着做了两个半小时，其间问过两次“不等答复”的求助，第三次标了要等（`wait=true`）。按 [17 §4.5](./17-exec-model.md) 这时不再派工、等人答复；评测台上没有人会答，题就停在“等你答复”，平台窗口剩下的近三小时全部空等。
>
> 按 [01 §2](./01-boundary.md)，开题的校验与求助的校验在内核（`reducer/problem.py`、`reducer/ask.py`），是体质，按 [01 §7](./01-boundary.md#7-体质修炼不经吞噬协议) 走规格变更表。全自动授权下（cz 2026-12-07），写法按推荐定，记在这里与合并请求里。

## 一、变更表

| # | 体质项 | 变更 | 位置（代码） | 理由 |
| --- | --- | --- | --- | --- |
| 013-1 | T1 | 开题的任务级偏好多一项 `prefs.unattended`（布尔，可选）：无人值守，这道题没有人会答求助。只收 `true`/`false`，别的拒；不给与旧版事件体相同。状态与状态视图原样带出 | `graph/…/reducer/problem.py`（`_prefs`）、`state.py`（注释）、`wire_schema.py`（`TaskPrefs.unattended`，`web/src/api/types.ts` 随之重新生成） | 评测台、定时跑这类场合开题的人就知道没人会看；这件事只有开题时说得清 |
| 013-2 | T4 | 求助：题标了无人值守时，`wait=true` 的求助拒（`forbidden_op`，说明“不会有人答复，不能停下等；wait 取 false 记下、接着做；拿不到的换路或在交付里写明”）。`wait=false` 的照收（不拦派工，留给事后看的人） | `graph/…/reducer/ask.py`（`_v_ask`） | 停下等一个不会来的答复等于停跑；会话收到拒绝后接着做，不结束 |

被量一侧（不算体质）：适配层处境里多一行“无人值守：没有人会答复求助……”，交付那一行不再说“人答复说给不了之后受阻可以当场交”（`adapter/…/situation.py`、`session.py`）；`pd kaiti --unattended` 把这一项写进开题批次（`pd/…/kaiti.py`）。网页新建页暂不出这一项（开题的人多是在场的）。

## 二、体质修炼的三问（01 §7 第 2 条）

| 问 | 答 |
| --- | --- |
| 比现有的强制点更严在哪里 | 013-2 更严：标了无人值守的题，要等的求助以前收、现在拒。013-1 是加一个可选的开题字段，不给时与旧版相同 |
| 哪些既有路径会因此改变 | 只有开题时带了 `prefs.unattended: true` 的题：求解会话提交 `wait=true` 的求助会被拒，会话接着做，题不会进 `asked` 状态。没带这一项（或带 `false`）的题行为逐字不变 |
| 旧事件回放是否逐字节不变 | 是。旧事件没有这一项；`_prefs` 只多认一个键，`_v_ask` 只在这一项为 `true` 时多拒一种 |

撤回：删掉 `_prefs` 里 `unattended` 那几行与 `_v_ask` 里那一段；已开的带这一项的题回放时会在开题那一步被拒（`prefs` 多了键），所以撤回之前先关掉这些题。

## 三、证据

| # | 要证明的 | 测试 |
| --- | --- | --- |
| 013-1 | 带 `unattended: true` 开题，状态与状态视图原样带出；不是布尔拒；`false` 照收、行为不变 | `graph/tests/test_exec_model.py::test_unattended_is_a_plain_flag_and_false_keeps_the_old_behaviour`、`test_an_unattended_task_refuses_waiting_asks_and_keeps_the_rest` |
| 013-2 | 无人值守的题：`wait=true` 拒（说明里有“无人值守”“wait 取 false”），题仍在 working、没有记下求助；`wait=false` 照收、不拦派工 | `test_an_unattended_task_refuses_waiting_asks_and_keeps_the_rest` |
| 013-1 | 线格式合 schema、`types.ts` 与 schema 一致 | `graph/tests/test_wire_schema.py` |
| 被量 | 会话里要等的求助被拒之后不结束、接着交付；处境里有无人值守那一行 | `adapter/tests/test_continuous_session.py::test_an_unattended_task_refuses_a_waiting_ask_and_the_session_carries_on` |
| 被量 | `pd kaiti --unattended` 写进开题的 `prefs`，不加没有 | `pd/tests/test_pd_kaiti.py::test_unattended_goes_into_the_open_prefs` |

## 四、体质改动行数

加 21 行、减 5 行，全在 `graph/src/` 的 4 个文件里：

| 文件 | 改动 |
| --- | --- |
| `reducer/problem.py` | +8 −3：`_prefs` 认 `unattended` |
| `reducer/ask.py` | +7：说明一行、`_v_ask` 拒要等的求助 |
| `wire_schema.py` | +5 −1：`TaskPrefs.unattended` |
| `state.py` | +1 −1：注释 |

## 五、裁决

- 全自动授权（cz 2026-12-07 11:02Z）下按推荐定：放在开题时说（任务级偏好），不做“求助等多久没人答就放行”——后者要一种新的事件（谁来宣布等不到），还会让在场的人离开一会儿就被跳过；无人值守是开题的人确知的事。
- 要等的求助是拒，不是悄悄改成不等：会话看得见这道题没人值守，下次就不会再问。
- 起因与读数来自 2026-12-08 第四轮评测，本地读数不进仓库。
