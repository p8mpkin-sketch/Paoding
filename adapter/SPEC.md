# adapter/：契约 4 Worker Adapter（会话边界）

规格：v1.4 §3.4；不变量 I2、I6。

## 实现的契约接口

- 模型容器：CLI 后端只有文件工具与三个代理工具 `exec` / `submit` / `show`，无命令执行能力。
  文件工具照 CLI 实际给的写：`--bare` 下自带工具只剩 Bash、Read、Edit，`--tools` 只在里面筛，`--restricted` 再去掉 Bash，所以只有 Read、Edit（`backend.FILE_TOOLS`；新建文件用 Edit，old_string 留空）。会话每一轮起来时核对 CLI 报的工具清单，提示词说有、清单里没有的记一条警告并写进会话记录的 `tools_missing`。
- 端点代理：换密钥、逐请求计量、超额拒绝；50%/80% 预算标记（§3.5.2）。密钥只在容器外。
- 工具端点（MCP）与十项后端绑定；任务包渲染与留档（登记为 authored 类）。任务包前缀字节稳定（CI 黄金测试）。
- `exec` 回显 8KB 截断，返回 ArtifactId。

## 官的声明

| 结构 | 官 | 标签 | 启用条件 | 退役信号 / 长存依据 |
| --- | --- | --- | --- | --- |
| 双容器、密钥隔离、代理工具 | 守门官 | T-0 | 常开 | 对抗面来自环境与目标内容 |
| 端点代理的预算硬顶 | 守门官 | T-0 | 常开 | 资源有涯（I6） |
| 代理工具的输出截断 | 感知官 | T-1 | 常开 | 取消截断不伤成本与解题率 → 放宽直至移除 |
| 三层视图与缓存友好布局 | 感知官 | T-1 | 常开；`view=full_dump` | 见 graph/SPEC.md |

## 依赖

`paoding_graph.contract`、`paoding_executor.contract`。

## 实现（D4–D6 假 CLI 版，离线预备）

| 模块 | 内容 |
| --- | --- |
| `proxy.py` | 端点代理：任务令牌换真实密钥（`x-api-key` 或 `Bearer` 都收，转发时只带真实密钥）；非流式 JSON 与 SSE 两种计量；`cost` 事件 `source=proxy`，幂等键 `cost:<租约>:<代理实例号>:<第几个请求>`；三道 429（任务预留、题上限、全局上限，默认 500 美元）；启动时从账本投影（`/budget`）恢复全局与按题的累计花费（`restore`），重启后硬顶不归零；作废令牌 401；先入账再写响应结束块 |
| `tools.py` | `exec` / `submit` / `show` 三个代理工具与 Op 翻译；`*_path` 登记为 authored；`claim_done` = 登记候选 + `request_judge`；`tmp_id`；同一操作连拒 3 次不再转发 |
| `mcp.py` | 工具端点：MCP 的 HTTP 传输最小子集；每会话一个随机路径，一个进程并行托管多个会话 |
| `package.py` | 任务包①–⑦渲染与留档；黄金文件 `tests/golden/reason_package.txt` |
| `backend.py` | 十项绑定的命令构造、`--mcp-config` 内容、模型容器的 `docker run` 命令（由 `container.py` 执行） |
| `container.py` | 模型容器启动器 `ContainerLauncher`：每个会话一张内部网络、一个端点中继、一个模型容器；`UnixBridge`（Unix 套接字 → 本机回环上的端点） |
| `relay.py` | 端点中继：跑在中继容器里，把两个端口的字节流原样转给挂载进来的 Unix 套接字；只用标准库 |
| `fakeupstream.py` | 假模型端点：本机回环上的 `/v1/messages`，usage 定值，不生成内容；测试台与组装根（`scripts/run.py` 的空配置）共用 |
| `fakecli.py` | 脚本化假 CLI：接受同一组参数，经代理发请求、经工具端点调工具、输出 stream-json |
| `session.py` | 会话运行器：状态机、续租、停滞判定、回合上限、收尾轮、`failed(no_output)`、会话记录留档、释放与令牌作废 |

### 会话接管沙箱（组装）

`SessionRunner.run` 在带 `exec` 的会话（bootstrap、explore）开始时按租约编译授权并起执行容器，结束时销毁；reason 会话不起容器。上限取所服务 Intent 的 `risk`，Bootstrap 取 r0，r2 规则只在该 Intent 已获批准时编入（规格 §3.6.2）。不服务于 Intent 的会话的上限在 `tools.solve_reach`：bootstrap 取 r0；开放道的求解与复核会话取 r1、标 r2 的不编；`AdapterConfig.approved_open` 开着时，做完模型的题（`Problem.exec_model = continuous`）上批了就开（体质修炼 006-9）：求解与复核会话编入授权范围里没撤销的全部规则，风险标注只作记录。这一项缺省关，组装根在把做完模型的题接到任务级环境的那一份打开：按租约的沙箱走闸门，只连得上本机的题目容器，别的目标编进去沙箱起不来。那里的规则都出自人：题面里写明的、扩权卡上批的、人登记的只读白名单命中的。调用方显式给 `sandbox_id` 时沿用旧行为（测试台的假执行层）。`Problem.env.base` 是基础规格名，经 `AdapterConfig.bases` 映射到镜像；开题时记下了镜像摘要的题（`env.baseline_ref` 写成 `<基础规格名>@sha256:<摘要>`，做完模型的题开在 `full` 上时）起的就是那一版，不查映射（`session.image_of`，变更表 006 第十七节）。

对外契约（`contract.py`）：`SessionPort`（司南按租约启动会话的入口）、`SessionRunner`、`AdapterConfig`、`SessionRecord`、`EndpointProxy`、`ProxyConfig`、`PriceTable`、`ToolEndpoint`、`CliBinding`、`fake_program`、`ContainerLauncher`、`local_launcher`。

`SessionRecord.tool_calls`：这个会话调了几次工具，会话还没起来就失败的是 0。司南的故障退避（`h2.sinan@3`）看它是不是一次都没调。

集成测试 `tests/test_integration.py`（需要 Docker）：假 CLI 经端点代理与工具端点，落到真的执行层与真的图服务。`tests/test_container.py`（需要 Docker）：假 CLI 跑在模型容器里，验容器内到得了工具端点与端点代理、到不了外网、宿主、题目容器。

### 任务级环境（执行模型重做 17 §6，1e 第一份）

`AdapterConfig.task_envs` 给了任务级环境（执行层的 `TaskEnvs`，形状是 `tools.EnvPort`）时，做完模型的题（`Problem.exec_model = continuous`）上的**求解会话**不再按租约起执行容器，而用这道题自己的那一个环境。三样同时成立才走这条路：接了它、题是做完模型、这道题开题时的那一版功法的 H3 写了 `continuous`（`h3.base@3` 起）。开在旧功法下的题、班次模型的题、复核会话、没接它的部署，逐字照旧。

| 做什么 | 怎么做 |
| --- | --- |
| 工作区 | 按题：`<root>/tasks/<题号>/workspace`。会话目录里的 `workspace` 是指向它的符号链接，模型容器与启动器照旧按会话目录认租约。不接力、不拷：换会话不换工作区 |
| 派工 | 每个求解会话开始时 `ensure` 一次（建、唤醒、认领、重建，或者在跑就对齐闸门）。规格：批了就开（`solve_reach` 带上题），档位 `packages` 加 `AdapterConfig.packages()` 给的包源表，`spans=True`，资源上限 `AdapterConfig.env_limits`（缺省执行层的 `TASK_LIMITS`）。起不来按失败释放，原因写“执行环境起不来：…” |
| 热对齐 | 人批了或撤了一条规则：`reconcile` 重编规格交给 `ensure`，网关当场对齐，执行容器不动 |
| 结束 | 会话结束、被叫停、被终止都不拆环境：它活到关题，由清扫钩子按题管 |
| 工具面 | `h3.base@3` 的 `continuous`：多 `jobs`、`env`、`ask_human`。`exec` 换成到时转后台的那一种（`wait_s` 缺省 120、至多 600；`background`；不收旧的 `timeout_s`），`show` 的区间放宽到 64 KB |
| 通知 | 执行层攒着的通知（后台任务跑完了、休眠时停了哪些任务）随任意一个工具的返回带出（`notices`），取走即清 |
| 求助 | `ask_human` 提交内核的 `ask`，凭据先遮掉（与 `request_access`、`deliver` 同一个做法）；内核查字段、只许在途的求解会话提交 |
| 交付 | 交付成功之后，停掉这道题环境里还在跑的后台任务（到停下为止的输出照常留档），返回里带 `jobs_stopped`（停了几个），停了的话 `detail` 多一句。交付之后工作区不再被后台任务改，复核拷到的就是交付时的样子；之后只有人的追问会再改它。停不了的不影响交付 |

组装根在有执行层的部署上把它交进来（`task_envs`，变更表 006 第十六节）；没有执行层的部署（`executor: none`）缺省 `None`，做完模型的题照旧跑在按租约的沙箱上。同一处由组装根给的还有：`approved_open`（人批过的规则一律编进求解会话）、`packages`（设置里的包源表，每次编规格时读）、`soft_line`（哮天犬的停滞软线）。

### 做完形态（执行模型重做 17 §4.3、§4.4、§5，功法 `h1.solo@3`，1e 第二份）

任务级环境上的求解会话用 `h1.solo@3` 求解形态里的 `continuous` 那一层（`package.overlay`，会话运行器与任务包同一个函数）：

| 做什么 | 怎么做 |
| --- | --- |
| 提示词 | `prompts/solve-continuous.md`。“你的处境”一节由 `situation.Situation` 渲染，每一项取自执行路径上读的那个值（`situation.py` 模块说明里的表）；扩权那段不说“没有任何出站权限” |
| 轮数 | 没有上限（`max_turns` 为 0，回合数不计） |
| 续接 | 没交付就停：用同一个会话标识续接，续接词说这次会话的钱与时间还剩多少；连续 3 轮空转（有模型请求、没有工具调用）换成三选一。停：交付、要等的求助、叫停或终止、软线（一轮收尾后）、CLI 自己出错、一轮一次请求都没有、连续 3 次停滞（`STALL_ROUNDS`） |
| 停滞 | 工具在途（`ToolHost.busy`）不计时；模型一侧超过 `stall_s` 没输出：SIGINT 中断、续接，10 秒不退就终止 |
| 随工具返回 | `crossed`（钱按预留、时间按墙钟上限，越过 50%、75%、90% 那一次）、`hint`（同一签名连续失败 3 次）、`guidance`（会话开始后人给的指导，只送一次） |
| 交付 | 成功后在环境里跑 `tools.MANIFEST_CMD`，留档编号放在返回的 `environment`；抓不到不影响交付 |

`AdapterConfig` 为此多三项：`soft_line`（哮天犬的收尾线，缺省 0.9）、`image_note`（实际起的镜像 → 一句话清单；组装根从镜像自己带的清单文件里读，变更表 006 第十七节换掉了按基础规格名登记的 `base_notes`）、`wall_clock`（毫秒，与事件账同一把钟）。处境里的镜像写实际起的那个：按摘要起的写基础规格名与摘要的前 12 位（`session.image_label`），全文在 `env status` 里。

测试：`tests/test_continuous_session.py`；与别的组件同源的三个值在 `tests/integration/test_situation_sources.py`。

测试：`tests/test_task_env_session.py`（真图服务、假 CLI、任务级环境的进程内替身：哪些会话用它、规格、工作区按题、热对齐、起不来、叫停不拆、工具形状、通知、求助、照旧的三种）；`tests/test_task_env_docker.py`（真容器与出口网关：到时转后台的那句话与任务号、等它跑完拿到 `shell:background` 的留档并能当交付的依据；环境被外面删掉之后下一次派工重建、工作区原样，会话在跑时没了的那句人话与原因码，回显里没有 `SandboxGone`）。

### 运行时扩权（`docs/design/runtime-grants/` §6，2026-11-19）

- `AdapterConfig.grants_runtime`（组装根给出读设置层 `grants.runtime` 的函数）为真时，会话多一个工具 `request_access {target: "host:port", why}`，系统提示在工具清单后补一段（`package.ACCESS_NOTE`）。入参只收这两个键，风险与动作不由申请方给。
- 工具转图服务的 `request_scope`（net、`connect`）。返回 `granted`（练习道白名单当场批下，或已在范围内；返回时闸门已对齐）、`pending`（进人的待办）、`denied`（人在本题拒过）。批下来但风险高于本任务上限、本会话没有执行容器、执行器不支持热对齐时，`granted` 附 `detail` 说明本沙箱里不开。
- 人批或拒之后，下一次 `exec` 的返回带 `access: [{request, status, target, reason?}]`，每个变化只报一次；`exec` 在运行命令之前先对齐，刚批下的地址这条命令就能用。
- 会话运行器 `SessionRunner.reconcile(lease_id)` 按当前 `Problem.scope` 重编授权交给执行器的 `reconcile`；会话循环看范围指纹（规则条数、已撤销下标），人批或撤销的那一刻就对齐，不等下一次工具调用。`AdapterConfig.grants_hot = False` 退回租约边界（设计 §12.2）。
- 测试：`tests/test_request_access.py`（真图服务、假执行层）、`tests/test_access_live.py`（Docker：练习道自动批下后紧接着的 `exec` 连得上；人在会话中途批准，闸门在下一次 `exec` 之前热加，执行容器不重建；撤销后下一次连接失败）。

### 模型容器（审计 P0-2）

真实后端（`backend.kind == "real"`）的 CLI 缺省在模型容器里起；假 CLI 也可以走同一条路径（配置 `"launcher": "container"`），集成测试就是这么跑的。`local_launcher`（宿主子进程）只留给假 CLI 的测试台与空配置。

每个会话三样东西，会话结束（`launcher.release`）一并拆掉：

| 名字 | 是什么 | 要点 |
| --- | --- | --- |
| `pd-model-<实例>-<租约>-net` | 内部网络 | `--internal` 加隔离网关（`gateway_mode_ipv4=isolated`，Docker 27.1 起）：没有出站路由，也到不了宿主；老版本退回普通 `--internal` |
| `pd-model-<实例>-<租约>-ep` | 端点中继 | 网络别名 `pd-endpoints`；8081 → 端点代理，8082 → 工具端点。连回 Adapter 进程的通路见下（`transport`），不持有任何密钥 |
| `pd-model-<实例>-<租约>` | 模型容器 | CLI 镜像；`--read-only`、`--cap-drop ALL`、`no-new-privileges`、`--init`、与 Adapter 同一 uid；只挂工作区、会话目录（只读）、HOME |

- `<实例>` 是每个启动器自己的一段随机标记。租约 id 由各实例自己的事件序号派生，同一台机器上两个实例的租约会同号；名字带上实例标记后，任意多个实例可以同时运行，谁也拆不到别人的容器与网络。Unix 套接字目录本来就是每个启动器各建一个临时目录。标签（属主、租约、角色）不变，孤儿清扫照旧按属主回收。
- 中继到 Adapter 的通路（`backend.transport`，缺省按平台）：`unix`（Linux）经只读挂载的 Unix 套接字；`tcp`（macOS）——Docker Desktop 的容器在虚拟机里，挂进去的 Unix 套接字连不通——中继另接默认网桥，带 `--add-host host.docker.internal:host-gateway`，经它连宿主本机回环上的两个端点，与评测台 baseline 同法。模型容器只在内部网络上，两种通路下都到不了宿主。中继起来后先从中继里对两个上游各走一个 HTTP 来回，不通就在开会话前报错（说明要换通路），不留到会话里变成“Connection reset by peer”。
- 容器内环境变量：`ANTHROPIC_BASE_URL=http://pd-endpoints:8081`、`ANTHROPIC_API_KEY=任务令牌`、`MCP_TOOL_TIMEOUT`（CLI 等一次工具调用的上限，`(WAIT_MAX_S + 120) × 1000` 毫秒：`exec` 与 `jobs wait` 至多等 600 秒才回，变更表 006 的 16.8）、`CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT`（工具端静默多久 CLI 就放弃，取同一个值；不设是 300 秒，等满 300 秒的 `exec` 会被掐掉）。`--mcp-config` 里的地址是 `http://pd-endpoints:8082/mcp/<会话路径>`。真实密钥只在端点代理进程里。
- 模型容器不在执行容器的网络上：连不到授权范围内的目标；执行容器不在模型网络上：连不到中继，也就连不到模型端点（3.6.4 的 4）。端点代理与工具端点仍只监听本机回环。
- 软线与终止送进容器：`docker kill --signal INT` 与 `docker stop`，不是只给宿主上的 docker 客户端发信号。收尾轮在同一张网络上另起一个容器，HOME 与工作区沿用。
- 容器与网络带执行层的属主标签（`paoding.sandbox`、`paoding.owner`、`paoding.lease`，`paoding.role` 取 `model` / `endpoints`），进程异常退出后由哮天犬的孤儿清扫回收。
- 取值上的缝隙记在 `docs/m0/dissent-p0-2-model-container.md`。

### 实现取值（待评审方确认）

- 工具入参（模型写的 JSON）只经图服务契约里的解析层 `Obj` 读，形状不对是 `schema_error`。`ToolHost.call` 只接 `BadBody`；宿主或下游的其它异常不再说成入参错误，工具端点把它报成 JSON-RPC `-32603` 内部错误并留栈（审计 P1-4）。

1. **计量取整**：每个请求按价目表折成毫美元后向上取整；价目表里没有的模型按最贵档计。cache 写入按输入价的 1.25 倍（价目表 `cache_write` 字段，密钥到位后与官网核对）。cost 事件没有 cache 写入的 token 字段，它只体现在 `usd_milli` 里。
2. **单请求超额**：额度在请求开始时检查、结束时入账，一个请求最多越过预留一次请求的花费。要逐 token 截断须在代理里改写流，M0 不做。
3. **续租**：不改 TTL，沿用司南领租约时定的值（规格写 TTL 120 秒，那是司南领租约时的取值）。
4. **`add_intent` 缺省预算**：Op 的 `budget_hint` 可省，内核的 `budget` 必填；省略时填 500 毫美元、600 秒。
5. **终局映射**：`final.outcome` 的 found→done，nothing 与 unsolved→nothing，failed→failed；交过 submit 而没给 final→done。
6. **幂等键**带工具宿主的实例号：同一租约换了宿主也不会撞上旧结果（测试里真撞上过一次，返回了前一个宿主的缓存结果）。
7. **⑤状态**只列非 open 的 Intent 与论断等级，让⑤随图增长得慢一些。
8. **工作区权限**：执行容器丢了全部能力，容器内的 root 写不了别人的目录，所以会话起沙箱前把工作区目录置为 777。M0 单机单用户可接受；多用户时改为容器内固定 uid 加属主映射。
9. **会话边界**：`SessionRunner.run` 里任何没预料到的异常都杀掉 CLI、按 `failed` 释放租约（`status = failed(error)`，原因写进 `cli.stderr.log` 与 `release.why`），再照常卸端点、撤令牌、销毁自己起的执行容器；司南跑会话的线程池会吞掉异常，不接住就会让租约悬到过期。执行层编不了或起不了这道题的授权（`ScopeError`，例如范围里有 M0 连不了的外部主机）时：要 exec 干活的会话不起 CLI、按失败释放；驱动程序的会话没有沙箱照常跑，地址类来源如实报抓不了。会话中途对齐出站闸门被拒，`reconcile` 返回 `unsupported`，申请工具与 `fetch` 照实告诉模型。

### 已知缺口

1. **3.4.5 的 5 后半（缓存读 > 0）与 7 的真机部分**要真模型，D4 真机验。假 CLI 对 `--tools`、`--restricted` 的模拟只证明绑定参数被传到了，不证明真 CLI 照做（`--bare` 收窄自带工具这一条就是假 CLI 没模拟、真机才看到的，2026-12-06）。模型容器路径同理：容器、网络、中继都用假 CLI 验过，真 CLI 镜像（HOME 布局、只读根文件系统下它还要写哪里）没有验过。
2. **判官 30 秒内的裁决随 submit 返回**：判官运行器还没有（D10），`submit` 目前只返回 id。
3. **3.4.5 的 3**（中途杀 CLI → 租约到期 → Intent 重开）的 reducer 侧已在 graph 测试里；端到端要哮天犬，下一个 PR。
4. **`check.inputs`** 拒绝：按异议 002 裁决，inputs 属于 JudgeRequest（勘误 E1）。
