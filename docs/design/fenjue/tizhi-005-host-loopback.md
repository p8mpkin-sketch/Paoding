# 体质修炼 005：宿主回环端口作为一种资源；表未命中的风险由批准的人标注（实现中，方向已裁）

> 起因：cz 2026-11-21 与 2026-12-01 两次实战撞上同一件事：任务里写着 `127.0.0.1:<端口>`，沙箱连不上。设计稿 [host-loopback](../host-loopback/README.md)（原 PR #143）§12 的十一条，cz 2026-12-01 全部照推荐裁定。它动事件账的校验（T4）、执行层与闸门（T2），都是体质，按 [01 §7](./01-boundary.md#7-体质修炼不经吞噬协议) 走规格变更表，不经吞噬协议。照 003、004 的做法，变更表与代码放在同一个 PR 里；本表随实现分步逐行补齐，每一行写明落在哪一个 PR。

## 一、变更表

| # | 变更 | 位置（代码） | 理由 | PR |
| --- | --- | --- | --- | --- |
| T2-1 | 沙箱的两张内部网络 `<sid>-net`、`<sid>-up-net` 建的时候加隔离网关。老版本 Docker 不认时退回普通内部网络并记警告；别的建网失败不当成不认 | `executor/…/runtime.py`（`_network`） | 现有缺口：只加 `--internal` 时沙箱连得到网桥在宿主上的网关地址，宿主上监听全部接口的服务不经授权、不经闸门就可达（设计 §7） | #181（第零步，单独先合） |
| T4-6 | 资源登记表加一种 `host`：外部资源；可申请，pattern 只有 `127.0.0.1:<端口>` 一种写法，动作只有 `connect`；不进只读动作表 | `graph/…/resources.py` | 宿主回环端口单独登记，`net` 的通配风险行与两种白名单天然带不上它（设计 §2） | 第一步 |
| T4-7 | 登记表加 `RESOURCE_MISFILED`：形状对、但该用另一种资源登记的 pattern，申请时拒并给提示。`net` 的主机部分是回环字面量时拒，提示改用 `host` | `resources.py`、`reducer/grants.py`（`_requested_rules` 三行） | 同一个服务不许有两种登记法，其中一种没有执行手段（设计 §2.1） | 第一步 |
| T4-8 | 登记表加 `RESOURCE_HUMAN_ONLY`：这类资源练习道信封与只读白名单都不许自动批，哪怕信封的资源清单里写了它、风险表给了 r0 | `resources.py`、`practice.py`（`rule_violations` 两行）、`reducer/grants.py`（`readonly_blockers` 两行） | `host` 一律人批：连上本机服务就能调它的全部接口，没有“只读”可言（设计 §5.1） | 第一步 |
| T4-9 | 登记表加 `RESOURCE_OPT_IN`，`Config` 加 `grants_resources`：缺省不接受申请的种类，这台部署没打开时谁申请都是 `not_enabled`（图服务替 Intent 追加的也一样） | `resources.py`、`reducer/common.py`、`reducer/grants.py`（`_v_request_scope` 三行） | 开关缺省关，验收通过后改缺省开（设计 §9、§12 第 8 条）。设置层的 `grants.host` 在执行层通路到位的那一步接上，这一步只有内核一侧 | 第一步 |
| T4-10 | 人批准时的风险：申请时风险表未命中、批准时的表也未命中的规则，批准的人可以标 r1 或 r2，不标即 r2。表命中的照旧只可上调。卡片多给 `risk_floors`（逐条可取的最低一档），与校验用同一个函数 | `reducer/grants.py`（`risk_floors`、`_v_grant_scope` 的人批一支）、`views.py`、`wire_schema.py` | 没事先登记的地址按 r2，开放道求解会话的上限是 r1，批了也不开。规格 3.1.2 的原话是“风险由授权的人逐条标注，缺省 r2”。这是对 runtime-grants §14 第 5 条在“表未命中”这一种情况下的修订，`net` 同样适用（设计 §5.3） | 第一步 |
| T2-2 | 执行层加资源种类插件 `HostLoopback`，编出 `ExecSpec.host_rules`（端口, 动作），与 `egress_rules` 分开 | `executor/…/compile.py` | 登记表与执行层插件的键集合必须一致（导入时就查）；这一步只编不开，通路在第二步 | 第一步 |
| T2-3 | 闸门到宿主的两条通路、回环垫片、对齐、焚决自己的端口硬拒、就绪自检 | `executor/…/runtime.py`、`gate.py` | 设计 §3、§4、§6.1 | 第二步（待做） |

读端与工作台（不算体质行数）：

- 第一步一起带的（否则 T4-7、T4-10 落了地却没有入口）：申请的两个入口（`request_access` 工具、方案分析取来源）经同一个纯函数 `paoding_adapter.access.rule_for` 把回环写法归一成 `host 127.0.0.1:<端口>`；扩权卡的风险下拉按 `risk_floors` 给档位并写明“由你标注”；`pd scope grant --risk` 的说明与卡片文字。
- 第三步：`request_access` 的返回文案与系统提示（遇到宿主回环地址去申请，不要猜名字）、全栈交出自己的端口。
- 第四步：扩权卡与时间轴的“本机服务”文案、任务页右栏照实说原因、设置页开关。

## 二、体质修炼的三问（这一次另加一问：有没有放宽的）

| 问 | 答 |
| --- | --- |
| 比现有的强制点更严在哪里 | T2-1 关掉一条不经闸门的通路。T4-7 多拒一类申请。T4-8 给两种自动批准各加一条挡板。T4-9 是一个缺省关的开关。T4-6、T2-2 加的是一种新资源，它的每一条规则都要人批、过风险上限、可撤销，与 `net` 同一条编译路径 |
| 有没有放宽的 | 有一处，T4-10：表未命中的规则原来批下来一定是 r2，现在批准的人可以标成 r1。放宽的只是“人能标到哪一档”，标的人就是规格 3.1.2 里说的“授权的人”；r0 仍只由风险表事先给；表命中的不变；不标仍是 r2；图服务的三种批准（练习道、只读白名单、随 Intent 审批）一行没动。这一处是 cz 逐条点明裁定的（§12 第 5 条） |
| 哪些既有路径会因此被拒 | 申请 `net` 而主机是回环字面量的（`127.x.x.x`、`localhost`、`host.docker.internal`、`0.0.0.0`）。这类规则今天批下来也没有执行手段。开题时直接写在 scope 里的不受影响（T4-7 只管申请） |
| 旧事件回放是否逐字节不变 | 是。五处都只在 `validate` 里；`apply` 没有改动；事件体没有新字段。旧日志里已有的 `net 127.0.0.1:…` 申请与批准照原样重放。`host` 一旦登记不能从表里删（事件只追加） |

## 三、证据

| 检 | 测试 |
| --- | --- |
| T2-1：沙箱与闸门连网关地址上的宿主服务被拒，带普通内部网络连得上的对照；热加时建的上游网络同样隔离；老版本退路与“别的失败不当成不认” | `executor/tests/test_gateway.py` 六条 |
| T4-6：登记表各行；只认规范写法；只有 `connect`；申请、人批、撤销、再申请、从头重放相同；被拒过不能再申请 | `graph/tests/test_host_resource.py`：`test_the_registry_rows`、`test_only_the_canonical_pattern`、`test_only_connect`、`test_request_grant_revoke_and_replay`、`test_denied_host_is_not_asked_again` |
| T4-7：六种回环写法都拒并提示；只是名字里带这些字样的主机照旧算 `net` | `test_net_refuses_loopback_literals_and_says_where_to_go`、`test_names_that_merely_contain_loopback_words_are_still_net` |
| T4-8：变异测试。练习道信封里没有它时落到人；信封与风险表都写到最宽也落到人（同一份信封下 `net` 的对照确实自动批）；只读白名单里塞了它也落到人；伪造图服务的批准被拒；开题的信封判定同一个函数 | `test_the_practice_envelope_never_approves_it`（两种）、`test_the_readonly_list_never_approves_it`、`test_a_practice_task_cannot_be_opened_with_it` |
| T4-9：关着时会话、人、混着申请都不收，`net` 照常 | `test_off_by_default_for_everyone` |
| T4-10：表未命中的可标 r1、不可标 r0、不标即 r2（`host` 与 `net` 各跑一遍）；表命中的只可上调；批准时的表盖过标注；一条申请里逐条各有各的下限；没记来源的旧申请不放宽；卡片给出逐条下限 | `test_a_rule_the_table_does_not_know_is_labelled_by_the_approver`、`test_not_labelling_means_r2`、`test_a_rule_the_table_knows_can_still_only_be_raised`、`test_the_table_as_it_is_at_approval_time_wins_over_a_label`、`test_mixed_requests_get_a_floor_per_rule`、`test_requests_recorded_before_risk_from_existed_are_not_loosened`、`test_the_card_says_what_each_rule_may_be_set_to`；`pd/tests/test_pd.py::test_scope_list_grant_revoke`（原来断言“不能往下改”的那一条，按裁决改了） |
| 风险表按种类匹配：再宽的 `net` 行也不给 `host` 定风险 | `test_net_risk_rows_do_not_reach_it` |
| 两个申请入口的归一：六种回环写法归成同一条规则；只是名字里带这些字样的、端口不合法的不归一；写法不同的同一个端口批一次就都算已批；开关关着是 `not_enabled`；方案分析取开在回环上的来源照常走申请、批准、下载 | `adapter/tests/test_request_access.py` 末尾三组、`test_tunshi_fetch.py` 与 `test_tunshi_tools.py`（原来把回环站点登记成 `net` 的夹具改登记成 `host`） |
| 扩权卡：表未命中的可选 r1、r2，缺省 r2，r0 不出现；标 r1 提交后规则按 r1 进范围；表命中的只可上调 | `web/tests/scope.test.tsx` 三条 |
| T2-2：`host` 规则编成 `host_rules`、不进出站地址；过风险上限、r2 批准、撤销、`touches`；只认规范写法；插件键集合与登记表一致 | `executor/tests/test_compile.py` 末尾三条 |

## 四、体质改动行数

随各步的 PR 写在 PR 说明里，合入后汇到这里。第零步：`executor/src` +35 −5。

## 五、裁决

cz 2026-12-01：设计稿 §12 十一条全部照推荐（a）。逐条与点明的四条见[设计稿 §12](../host-loopback/README.md#12-裁决)。
