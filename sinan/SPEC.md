# sinan/：司南（调度，外壳）

规格：v1.4 §4.1；D11 做最小循环。目录由异议报告 001 第 1 项新增（2026-11-17 裁决采纳）。

## 实现的契约接口

- 读 `GET /v1/problems/{pid}/work`（图服务派生的可做事项），决定先做什么；申请租约并同时预留预算（`POST /v1/problems/{pid}/leases`）。
- 按租约启动会话：调用 Adapter 的契约接口，不读 Adapter 内部状态。
- 只读估值类字段（`expected_gain`、knot、unlocks）排序；不写任何等级相关的东西（I8）。

## 已落地（M0 最小循环）

`paoding_sinan.contract`：`Sinan(cfg, graph, reader, blobs, sessions)`、`SinanConfig`。

- `pick(pid)`：只读。从 `/work` 里挑下一项，返回 `{"do": 项}`、`{"wait": 原因}` 或 `{"stop": 原因}`。任务种类的先后是 bootstrap → reason → explore；explore 之间按 `expected_gain` 从高到低。
- `dispatch(pid)`：对挑中的项申请租约（同时预留预算），把会话交给线程池就返回 `{"started": 项, "lease": id}`；开不了时返回与 `pick` 同形的等待或停机原因。
- `collect(timeout, pid)`：收回跑完的会话。会话线程里的异常变成一条 `status="crashed"` 的记录，不带倒调度线程。
- `step(pid)`：`dispatch` 后等这一个会话跑完，返回它的结局（串行用法）。租约被拒时停机并带回拒绝码。
- `run(pid, max_steps, between)`：循环到关题、需要人或没有可做的事。每一轮把能开的会话都开出去，再等至少一个跑完。`between` 在每一轮之前被调用，单进程部署里用来驱动判官运行器；多进程部署里判官自己轮询，不传。

### 并发（审计 P1-3）

会话在线程池里跑，`SinanConfig.max_sessions` 是本实例同时在途的会话上限，默认 3，取 1 即串行。调度本身仍是单线程、确定性代码。

- 同一 Intent 同时只有一个会话：内核的租约互斥（同一目标上已有在途租约则 `conflict_leased`，在途的 Intent 也不在 `/work` 里）；司南另记一张在途表，上一个会话的线程没收回之前不再开同一项。
- Reason 每题互斥：内核同样只给一个在途的 reason 租约。Reason 该跑或正在跑时不开新的 Explore，已在途的 Explore 不打断。
- 租约的幂等键带着项本身（`sinan-lease:<题>:<seq>:<种类>:<目标>`）：同一 seq 上接连领两个租约，后一个不会被当成前一个的重放。
- 别的会话还占着预留时，`over_budget` 是等待，不是停机。
- 取值上的缝隙记在 `docs/m0/dissent-p1-3-sinan-concurrency.md`。
- 预留：bootstrap 与 reason 取配置值（bootstrap 不超过 `bootstrap_share × cap`）；explore 取 Intent 的预算，不超过 `explore_cap`。
- 题面从 Origin 的 `statement_ref` 读出，交给会话。

### 故障退避（h2.sinan@3，执行模型重做 17 §4.3 第 4 条）

做完模型的题上，求解会话一次工具调用都没有就结束、并且结局是故障或什么都没做（释放的结局 `failed`、`expired` 或 `nothing`，或会话线程里抛了异常）时，接连的次数加一，再派之前等 `min(cap_s, base_s × 2^(n−1))` 秒（功法参数 `backoff`，`h2.sinan@3` 取 2 与 300）；退避只挡求解会话：等着的时候 `pick` 把 `solve` 从候选里拿掉、照常挑别的（例如交付之后人追问时还没派的复核），都不剩才回 `{"wait": "backoff", "retry", "in_s", "wait_s", "why"}`。别的结局（交付、求助、被叫停，以及调过工具之后才失败或才以 `nothing` 结束的）清零。只看开题时钉住的编排：钉在 `h2.sinan@2` 的题不退避。

- `backoff(pid)`：此刻是否在退避，不进事件账（17 §4.6）。组装根经 `GET /v1/problems/{pid}/retry` 给任务页。
- `retry_now(pid)`：人点“立即重试”（`POST` 同一路径，只认人的令牌），这一次不用等，次数不清。
- 钟由组装根给（`SinanConfig.clock`，单调秒数）；本模块不读时钟，不给钟就不退避。读的是 `SessionRecord.tool_calls`。
- 以 `nothing` 结束、一次工具都没调的也算（17 §4.3 第 4 条末句，接线那一份加的，变更表 006 的 16.6）：不然组装根打开之后，一个起来就说“没事可做”的会话会一个接一个地起。
- 子任务（带目标的 solve，体质修炼 011，焚决 19 YH4）不在退避里：它们只领一次租约，出错由主循环决定要不要再交；主循环在退避时，等着派的子任务照派。

### 子任务（体质修炼 011，焚决 19 YH4）

`/work` 给的带目标的 `solve`（`target` 是 `sp_<seq>`）是主循环交给子任务的一项。司南照常领租约：预留就是主循环分给它的那一份（`usd_milli`），时限是给的那段（`wall_s`，没给就是题的时限）。本模块不决定分不分、分多少：那是主循环那条会话的事（会话里的 `spawn` 工具，或 `h2.sinan@5` 起适配层以主循环的名义自动分派，见下节），内核做机械检查。

### 先广后深与自动分派（h2.sinan 的 `broad_first`，焚决 19 YH5、20 BJ1–BJ3；`@5` 起缺省开）

功法参数 `broad_first = {on, pass_share, item_min_s, item_cap_s, auto, parallel, deep_cap_s, max_tries}`（后四项 `h2.sinan@5` 起有）。`on` 为 `false`（`h2.sinan@4` 的取值）时什么都不变。`on` 开、`auto` 没开时由适配层用：做完模型的主循环在处境里读到第一遍怎么分（每项的时限取离收尾的时间的 `pass_share` 按没开始、也没交出去的项数均分，夹在 `[item_min_s, item_cap_s]` 里；钱取这次会话预留没花的 `pass_share` 按项数均分），`spawn` 不给 `minutes` 时按这一份给时限。`auto` 也开着（`h2.sinan@5`）时，适配层（`paoding_adapter.autopilot`）在主循环每次工具调用之后替它把计划里没做完的项交给子任务（同时至多 `parallel` 个；第一遍短时限，到时没做出来的换一个新的子任务接着做，剩下的项越少每次给得越长、至多 `deep_cap_s`，每项至多 `max_tries` 次），计划里还有它会再交的项时主循环的交付先不收。这些都以主循环的租约提交 `spawn`，内核照旧逐条校验。

司南的派工不因它改变：子任务照 `/work` 的次序领租约，同时在做的个数仍受 `max_sessions` 约束。组装根的 `max_sessions` 缺省 5（主循环加 `parallel` 个子任务）；配得比 `parallel + 1` 小时，多出来的子任务排队，时限从领租约起算、排队不吃时限，只是一遍走得慢。

司南提交的只有 `lease`（I8）；judge 项不归它领。M0 的循环在进程内经 `GraphPort`、`GraphReader` 读写，与 HTTP 的 `/work`、`/leases` 是同一个投影与同一条提议通道。

部署形态：`scripts/run.py`（组装根 `scripts/stack.py`）在一个进程里起图服务、判官运行器、司南、哮天犬，各自一个循环并行；司南每道未关的题一个实例与一个调度循环，`collect` → `pick` → `dispatch`，会话在该实例的线程池里并行（配置 `max_sessions`，组装根缺省 5，`SinanConfig` 缺省 3）；会话的开始与结束各记一行日志，等待与停机原因只在变化时记一行。关题时还在途的会话由该循环叫停。判官与司南并行，所以 `wait_for_judges` 也看在途的判官租约。

T-1 开关（`SinanConfig`）：`order_by_gain`（关掉后按 `/work` 的顺序）、`wait_for_judges`（判定未决时不开新任务；“未决”= `/work` 里还有 judge 项，或判官已领走请求而裁决未落盘）、`thin_bootstrap`（Bootstrap 的预留封顶）。

端到端纵切在 `tests/integration/test_e2e.py`：开题（HTTP）→ Bootstrap → 判定 → Reason → Explore → 判定 → 图服务自动关题，替身执行层与真 Docker 各一条。

## 官的声明

| 结构 | 官 | 标签 | 启用条件 | 退役信号 / 说明 |
| --- | --- | --- | --- | --- |
| 排序循环本身 | 守门官以外的纯代码 | — | 常开 | 读 `/work`、申请租约，是确定性代码，不调用模型 |
| 规则表（按画像选外壳规则、认领规则） | 感知官 | T-1 | 常开 | 模型自选策略不劣于推导出的规则 → 三轴只作报告字段 |
| Bootstrap 先瘦后厚 | 感知官 | T-1 | 常开；开关 `bootstrap_share` | 见附录 B |

## 依赖

`paoding_graph.contract`、`paoding_adapter.contract`。不被任何组件依赖。
