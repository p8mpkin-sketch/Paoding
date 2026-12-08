# 体质修炼 012：写明的上限照原文取，起草不可用时要人勾“按缺省开”

> 设计 [19 YH8](./19-after-r3.md#yh8-起草稳定)（N5、N6）。第三轮评测里同一个题面起草了七次：档位一次猜易、四次猜中、一次猜难，预算在 2 美元与 6 美元之间来回；起草时模型端点断过两次，题按缺省的 2 美元、30 分钟开了出来，卡上只多一条说明，预检脚本照样提交了批次。
>
> 按 [01 §2 第 2 条](./01-boundary.md)，`vet()` 与 `override()` 归 T1，是体质，按 [01 §7](./01-boundary.md#7-体质修炼不经吞噬协议) 走规格变更表。全自动授权下（cz 2026-12-07），写法按推荐定，记在这里与合并请求里。与 [008](./tizhi-008-draft-soft-fields.md) 同一处（`vet()` 的预算一段）、同一种写法（只动取不取缺省的项，说明落 confirm 一档）。

## 一、变更表

| # | 体质项 | 变更 | 位置（代码） | 理由 |
| --- | --- | --- | --- | --- |
| 012-1 | T1 | 金额（时长同理）起草没有指认、也没有给错丢掉时，`vet()` 先看原文里有没有**写明是上限的那一处**：金额所在的那一句里有上限的说法（预算、花费、最多花、不超过、上限、budget 等；时长是时限、以内、之内、截止、within、deadline 等），并且这样的金额只有一个值（同一个值说两遍算一处）。有就按原文取，出处记“摘”（那个区间），说明“原文写明的上限；起草没有指认它，按原文”，另出一条 `stated_money` / `stated_duration`（confirm 一档）替掉原来的 `unclaimed_*`。值不止一个、句子里没有上限的说法的，不替人挑，照旧按档位取先验并说一句起草没有指认。起草不可用、按原话开的题（[004](./tizhi-004-raw-open.md)）也这样取：这一步是确定性的，不调模型。起草给错、丢掉的那一项（008）也这样取，那条 `draft_field_dropped` 改说“按原文写明的时限取”，不另说一条。取到的值照旧被单题硬顶裁剪。外部裁决的题时长不进预算（平台时限进截止时刻），不看时长 | `qicao/…/vet.py`（`_LIMIT_CUES`、`stated_limit`，`vet()` 预算一段的 `own`/`adopted`、说明那一段） | N5：题面写明了的上限不该随起草这次怎么猜而变。以前起草没指认就用档位的先验，只出一条“起草没有指认它，用的是默认值”，同一个题面两次开出的预算能差三倍 |
| 012-2 | T1 | 起草不可用、按原话开的题，`Vetted.needs_ack = "defaults"`：起草服务不给批次（`ops` 为空，与命令外发 `"command"` 同一条路），`ops.batch()` 拒（“人勾‘按缺省开’之前不开题”），`pd kaiti` 不加 `--yes-defaults` 不开（退出码 3）。人在确认卡上勾“按缺省开”（`override(…, {"ack_defaults": true})`）后才给批次，出处账加一行 `draft.ack`，来源记“人”。`draft_unavailable` 那条说明改说“金额与时长只认写明是预算、时限的那一处，其余用默认值……勾选‘按缺省开’之后才能创建”。网页新建页：起草不可用时卡片不再回车即开，“目标与题面”一组多一个勾选框，没勾时“创建任务”灰着 | `qicao/…/vet.py`（`Vetted.needs_ack` 注释、`vet()` 末尾、`override()` 的 `ack_*` 两项）、`qicao/…/ops.py`（`batch`）；被量一侧 `pd/…/kaiti.py`（`--yes-defaults`）、`web/src/pages/Kaiti.tsx`、`web/src/api/kaiti.ts`、`web/src/model/kaiti.ts` | N6：模型端点断线时题按缺省开出来，确认卡上只是一条说明；开放道回车即开，第三轮的预检脚本拿到批次就提交了，没有人看那条说明 |

19 YH8 原写“`/v1/problems` 收到没勾的批次拒”。实现落在给批次这一头：起草服务在 `needs_ack` 未清时不给批次，`ops.batch()` 也拒，与命令外发那一项（`"command"`）同一条路。内核不认识“这份批次是不是原话开的”，`/v1/problems` 照旧收人手写的批次（高级模式），这不是起草这一层能管的。按推荐定，记在这里。

## 二、体质修炼的三问（01 §7 第 2 条）

| 问 | 答 |
| --- | --- |
| 比现有的强制点更严在哪里 | 012-2 更严：起草不可用的题以前直接给批次，现在要人勾一项才给。012-1 是改取值：起草没指认、原文写明是上限且只有一个值的，取原文而不取档位的先验；取到的值照旧过单题硬顶，取不到的照旧走先验。授权范围、判据、目标一处没动 |
| 哪些既有路径会因此改变 | 012-1：原文写明了预算或时限、起草没指认（或给错丢掉、或起草不可用）的题，预算换成原文的数，说明从 `unclaimed_*` 换成 `stated_*`。012-2：起草不可用、按原话开的题（只会进开放道）不再回车即开，网页与 `pd kaiti` 都要人多勾一项。起草可用、指认了金额与时长的题，结果不变 |
| 旧事件回放是否逐字节不变 | 是。改的是开题之前的起草与校验，开题事件的形状、内核的 `validate`/`apply` 都没动。勾了“按缺省开”的题出处账里多一行 `draft.ack`，出处账是开题时登记的一份材料，不进事件的形状 |

撤回：012-1 删掉 `stated_limit` 与 `vet()` 里 `own`/`adopted` 那几行，说明那一段回到只出 `unclaimed_*`；012-2 删掉 `vet()` 末尾的 `or ("defaults" if raw else None)`、`override()` 里 `ack_defaults` 那一项与 `batch()` 里那一行，网页与 `pd` 的勾选随之不再出现。事件与状态都不留痕迹。

## 三、证据

| # | 要证明的 | 测试 |
| --- | --- | --- |
| 012-1 | 原文“预算 3 美元，4 小时以内交”，起草没指认，档位一次猜易、一次猜难：两次都是 3 美元、4 小时，出处记“摘”，说明是 `stated_*` 不是 `unclaimed_*` | `qicao/tests/test_qicao.py::test_a_stated_limit_is_taken_as_written_whatever_tier_the_draft_guessed` |
| 012-1 | 不是写明的上限不取：商品价格与换算的时长（句子里没有上限的说法）、两处不同的预算；同一个值说两遍照取；超过单题硬顶照旧裁 | `test_a_stated_limit_needs_a_limit_word_and_a_single_value` |
| 012-1 | 起草给错的时长丢掉之后，原文写明“2 小时内做完”的照原文取，那条说明改说按原文，不另出 `stated_duration` | `test_a_dropped_field_keeps_the_rest_of_the_draft_and_says_so` |
| 012-1、012-2 | 起草不可用：原话里写明“预算 2 美元”的取 2 美元，没写时限的照旧按档位；`needs_ack == "defaults"`，`batch()` 拒；勾了之后出处账多一行 `draft.ack`（来源“人”），`batch()` 给出开题；不勾原样；`ack_defaults` 不是布尔拒 | `test_without_a_draft_an_open_task_opens_on_the_raw_statement` |
| 012-2 | 起草服务：起草挂了的第一次应答没有批次；带 `ack_defaults` 才有；交回 raw 改预算也还要勾 | `qicao/tests/test_qicao_service.py::test_without_a_drafter_an_open_task_still_gets_a_batch`；`test_stated.py` 里三条起草不可用的服务测试改成带勾 |
| 012-2 | `pd kaiti` 起草不可用：只加 `--yes` 不开（退出码 3，提示 `--yes-defaults`）；加 `--yes-defaults` 开，原文写明的 3 美元照取 | `pd/tests/test_pd_kaiti.py::test_raw_draft_needs_yes_defaults` |
| 012-2 | 网页：起草不可用时不回车即开，“创建任务”灰着、没有提交；勾“按缺省开”之后重新校验（带 `raw` 与 `ack_defaults`）、创建 | `web/tests/kaiti.test.tsx`（起草不可用那一条）、`web/tests/stated.test.tsx`（不生效的部署那一条）；假服务的应答由 `web/tools/record_kaiti.py` 重录 |

## 四、体质改动行数

加 74 行、减 17 行，全在 `qicao/src/` 的 2 个文件里：

| 文件 | 改动 |
| --- | --- |
| `vet.py` | 加 72 减 17：`Vetted.needs_ack` 注释、`draft_unavailable` 的说明文字、预算一段的 `own`/`adopted`、`stated_*` 与丢掉那一项的说明、`vet()` 末尾的 `"defaults"`、`override()` 的两项勾选合成一个循环、`_LIMIT_CUES` 与 `stated_limit` |
| `ops.py` | 加 2：`batch()` 对 `"defaults"` 另说一句 |

被量一侧（不算体质）：`pd/…/kaiti.py` 加 10；网页三个文件加 15 减 5；`web/tools/record_kaiti.py` 加 4，`web/mock/kaiti.json` 重录。

## 五、裁决

- 全自动授权（cz 2026-12-07 11:02Z）下按推荐定：上限的说法只认同一句里的词，值只认一个；起草不可用一律要勾（哪怕预算与时限都取到了原文：题名与目标也是原话，人要知道这一点）；拒在给批次这一头，不动内核。
- 起因与读数来自 2026-12-08 第三轮评测，本地读数不进仓库。
