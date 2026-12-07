# 做完模型对照：专用实例的切换与回滚（运行手册）

给跑对照的人。对照是什么、为什么跑，见 [18 第 6.7 节](../../docs/design/fenjue/18-v1-plan.md)。已知坑、做完模型的题怎么连评测台，见 [17 附篇](../../docs/design/fenjue/17-exec-model-compare-prep.md)（下称附篇）。本手册只写四件事：

1. 实例怎么起；
2. 切到做完模型要改哪几处；
3. 切回班次模型要改哪几处；
4. 怎么回滚。

组装配置样例是同目录的 [`compare.yaml`](./compare.yaml)。读数不进本文，也不进仓库。

**什么时候跑由 cz 发令。** 不与起点轮（M0-R）同时跑。跑的期间那台电脑上不并行别的重活，别的项目的也算；违反了，那一批标「负载受扰」，重跑（18 第 7.3 节）。

## 0. 两层设置，别弄混

| 层 | 在哪里 | 怎么改 | 什么时候生效 |
| --- | --- | --- | --- |
| 组装配置 | `compare.yaml`（`--config` 给的文件） | 改文件 | **重启实例**才生效；只对之后建起来的环境起作用 |
| 设置 | 实例数据目录里的设置存储 | 设置页，或 `pd settings set <键路径> <值>` | 写一次就是一个新版本，**之后开的题**照新版本抄入；在跑的题不变 |

`pd` 的写法：`uv run pd --url http://127.0.0.1:<口> --home <数据目录> settings set <键路径> <值>`，令牌取 `PD_TOKEN`，或 `--token-file`（缺省是 `<数据目录>/human.token`）。改之前先 `settings show` 看一眼当前版本。

## 1. 起实例

```bash
export <放密钥的环境变量名>=…          # 只在这个终端里
uv run python scripts/run.py --home <对照用的新数据目录> --port <口> --config scripts/trial/compare.yaml
```

起来之后先核三样：

- `/healthz` 的 `executor.continuous` 是 `{base: full, image: paoding-full:1, digest: sha256:…}`。如果写着 `missing: true, using: basic`，说明镜像没建，先 `docker build -t paoding-full:1 scripts/images/full`（附篇第 1.3 节）。
- 中继 `pd-relay-8810` 在跑、在 8810 上听（附篇第 3.1 节）。
- 起跑前清残留网络（附篇第 4.6 节那段命令）。

## 2. 切换：两个方向各改哪里

### 2.1 班次模型 → 做完模型（对照用）

**必须改的只有一处**：

| 层 | 改什么 | 命令 |
| --- | --- | --- |
| 设置 | `lanes.exec_model` 改成 `continuous` | `pd … settings set lanes.exec_model continuous` |

**对照要和那次正式评测对齐的几处**（都在设置里，逐项核，不对就改）：

| 设置项 | 取值 | 为什么 |
| --- | --- | --- |
| `lanes.open` | `true` | 开放道开着 |
| `grants.runtime` | `true` | 运行时扩权；题面地址开题即批也要它开着 |
| `grants.statement` | `true`（不写即开） | 题面里写明的中继地址开题即进范围 |
| `models.routes.solve` | 与评测台登记的模型一致的那个档案 | 求解会话用哪个模型（附篇第 4.8 节）。开一道题后看端点代理的日志核一次 |
| `lanes.review` | 与那次正式评测相同 | 两边的复核开关要一样（附篇第 4.4 节） |
| `caps.open_usd_milli`、`caps.open_wall_s` | 不低于那次每道题的预算与时限 | 开题时超过上限会被拒 |
| `risk` | 带上 `{resource: net, pattern: "pd-relay-8810:*", actions: [connect], risk: r1}` 这一行 | 附篇第 3.4 节。**整张表替换**，原有的行要一起写上 |

**组装配置**：`compare.yaml` 照样例就是对照要的样子：`companions: [pd-relay-8810]`、`stall_s: 600`、`env_hibernate_s: 300`，`continuous_base` 不写即 `full`。不用为切换改它。

切完后，**先拿一道题走一遍**（附篇第 0 节第 7 条）。看三处：开题批次的题面地址表里 `pd-relay-8810:8810` 是开的；任务页右栏「可以访问」里有它；会话的第一条连它的命令通了。

### 2.2 做完模型 → 班次模型（切回）

| 层 | 改什么 | 命令 |
| --- | --- | --- |
| 设置 | `lanes.exec_model` 改成 `shifts` | `pd … settings set lanes.exec_model shifts` |
| 设置 | 风险表里中继那一行**留着** | 班次模型的求解会话只编入 r1 及以下的规则。命中这一行才是 r1；没有它按 r2，批了也连不上（附篇第 3.4 节） |
| 组装配置 | 不用改 | `continuous_base`、`companions`、`env_hibernate_s` 只作用于做完模型的题与任务级环境。班次模型的题走按租约的沙箱，不看它们 |

切回只影响**之后开的题**。已经开着的做完模型的题照旧做到做完为止；要它们停，在任务页上叫停或关题。

### 2.3 在跑的题会怎样（两个方向一样）

一道题的执行模型在开题那一刻定下，记在开题事件里（`exec_model`），之后改设置不影响它。开题时定下、之后不变的还有：镜像那一版（`baseline_ref`）、那一版功法、题面地址进不进范围、预算与时限、开不开复核。每次派工时读当时设置的只有两样：包源表，和会话用哪个模型档案。附篇第 2.2 节有全表。

## 3. 回滚

按影响从小到大，做到哪一级够了就停：

1. **之后的题回到班次模型**：就是第 2.2 节那一条，`lanes.exec_model shifts`。
2. **之后的做完模型的题不用 full 镜像**：`compare.yaml` 的 `executor` 一节写 `continuous_base: basic`，重启。已经开在 full 上的题照旧起开题时那一版；要回 basic 只能关题重开（cz 2026-12-06 定）。
3. **之后的题不再开题即批题面地址**：`pd … settings set grants.statement false`。已经进了范围的规则不会被撤，要撤在任务页上撤。
4. **整个对照作废**：停掉实例，换一个新的数据目录重起。旧的数据目录留着，不要删，事件账是记录。

**不要做的：**

- 不要用换回旧代码的办法回滚同一个数据目录：新内核多了几种事件，旧代码重放读不懂（附篇第 2.3 节）。
- 对照期间不重启实例、不换代码版本、不重建中继（附篇第 4.11 节）。
- 对照期间不跑 `docker image prune` 与 `docker system prune -a`：开在旧版镜像上的题会起不来（附篇第 2.4 节）。

## 4. 跑完

- 读数取完后把题都关掉，不要留着等 7 天自动关（附篇第 4.3 节）。
- 设置要不要切回班次模型由 cz 定；切回就照第 2.2 节。
