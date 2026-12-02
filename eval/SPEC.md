# eval/：评测台

规格：v1.4 §7 D14、§8、变更表 A2。瘦基线三臂（baseline、Bk、Bn）与 full：同一模型、同一 Goal 判据、同一端点代理与价目表计量（红线 5），瘦基线三臂都在执行层同款沙箱里跑。

## 官的声明

| 结构 | 官 | 标签 | 启用条件 | 说明 |
| --- | --- | --- | --- | --- |
| 对照臂运行器 | 量具 | T-0 | 常开 | 只产生读数，不驱动行为 |
| 归因表 | 量具 | T-0 | 常开 | 日志上的投影（M1） |

## 两种模式

| 模式 | 形态 | 工具面 | 终态由谁定 | 读数来源 | 需要 Docker |
| --- | --- | --- | --- | --- | --- |
| `baseline`（单 CLI 直连，规格里的 B1） | 单个 CLI 会话，在执行层同款沙箱里跑，经中继直连端点代理 | 原生工具面原样（Bash、Read、Write、Edit、Glob、Grep；不挂代理工具） | 本地 exact_match：工作区 answer.txt 的 sha256 与判据相等 | 端点代理计量（进程内计量账）；`events` = CLI 回合数 | 真题是（`--image`）；干跑可在宿主上 |
| `full`（全栈流程，M0 报告里的 B1b） | `scripts/run.py` 整套系统，人经 HTTP 开题后旁观 | 代理工具 exec / submit / show，执行层沙箱 | 判官独立裁决，图服务写终态 | 图服务的 `/budget` 与事件日志；`events` = 本题事件数 | 是 |

说明：规格 §8.3 里的 B1b 原指“瘦基线换用代理工具面”的单会话；M0 报告与本运行器里的 `full` 是全栈（司南 + 代理工具 + 沙箱 + 判官），
即庖丁本身的最简形态。B1b 的单会话形态尚未单独做。

## 对照臂：Bk 与 Bn（`src/paoding_eval/arms.py`）

规格 A2：独立重试本身就能涨解题率，所以只和 B1 比会虚高。庖丁赢 Bk 才说明共享状态有价值，赢 Bn 才说明图和等级有价值。
三条瘦基线臂共用一个核心：若干轮，每轮若干个独立的 CLI 尝试，每个尝试一个新沙箱、新工作区（与 baseline 同一套闸门与中继），
同一个端点代理计量。

| 臂 | 每轮 | 轮数 | 尝试之间共享什么 | 何时停 |
| --- | --- | --- | --- | --- |
| `baseline`（B1） | 1 个尝试 | 1 | 无 | 跑完 |
| `bk`（等成本独立重试） | 1 个尝试 | 到预算，或 `--rounds`（缺省 20） | 无 | 任一次解出，或花费到预算 |
| `bn`（共享笔记） | W 个并行尝试：W = max(1, ⌊预算 ÷ `--unit-usd`⌋)，不超过 `--workers`（缺省 3） | 到预算，或 `--rounds`（缺省 10） | 一份只追加的 `NOTES.md` | 同上 |

- **等成本**：`--budget-usd` 取 full 臂在同一道题上的每题成本（口径见下一节）。预算有两道闸：
  - 全臂共用一个硬顶：预算交给端点代理作这道题的上限，全臂累计花费到额后，代理不再放行任何新请求（429）。
  - 每轮开始前定宽度：按“至今单次请求的最高花费”（还没有请求时按 1 毫美元）估每个尝试至少要多少钱；剩余预算不够分给
    `--workers` 个就收窄到够分的个数，一个都不够就停。各尝试的代理预留之和不超过剩余，没有向上兜底。`meta.arm.widths`
    记每轮实际开了几个。
  - **能保证的界**：代理在请求前放行、在响应后按实际用量计费，单个请求的花费事先不知道。所以越过预算的只可能是预算被越过
    那一刻同时在途的请求：越过量 ≤ 在途请求数 × 单次请求最高花费。Bk 每轮只有一个尝试，界是一次请求；Bn 的第一轮还不知道
    单次多贵，界是 `workers` 次请求。实际越过量记在 `meta.arm.over_budget_milli`。要把界收到 1 毫美元，代理必须在放行前
    估出请求的花费上限（输入 token 上限 + `max_tokens` × 输出价），这会在预算末段拒掉大部分请求，改变臂的行为，没有做。
  - bk、bn 不给预算也不给 `--rounds` 时拒跑。
- **Bn 的笔记**：每轮开始时把共享笔记拷进各工作区的 `NOTES.md`，提示里说明它是协作者共享的、只许追加；轮末收回每个 Worker
  在原内容之后追加的部分，按“`## w<序号> · 第 <轮> 轮`”接到共享笔记后面。改动了已有内容的那一份整个丢弃，记进 meta。
  同一轮里的 Worker 彼此看不到对方这一轮的追加（轮是同步点）；没有图、没有等级、没有判官，这正是 Bn 要隔离出来的变量。
- **终态**：任一尝试解出即 `solved`；全部尝试 `failed` 即 `failed`；否则 `unsolved`。`cost_usd` 是全部尝试的总花费，
  `events` 是全部尝试的回合数之和，`duration_s` 是整臂的墙钟。
- **产物**：`log_dir/r<轮>-w<序号>/` 是每个尝试（工作区、`cli.stream-json`、`gate.jsonl`），Bn 另有合并后的 `NOTES.md`；
  `meta.json` 多出 `arm`（workers、rounds_max、budget_usd、stopped_by）、`attempts`（逐次终态、花费、回合、到目标的连接数）
  与 Bn 的 `notes`（字节数、被丢弃的改写）。
- **未做**：尝试之间不重置题目容器（与 full 相同：一道题开着时环境不重建）。如果题目有会被尝试改坏的状态，这一点对 Bk、Bn 更不利。

## 等成本的口径（cz 2026-11-19 裁定）

C_full 记 full 臂在同一道题上的每题成本。裁定：

1. **主口径 A**：每条瘦基线臂（baseline 之外的 bk、bn）的总预算 = C_full，`--budget-usd` 取它。四臂同一个分母，
   G2 的成本倍数、G3 的 R 直接可比。
2. **Bn 的宽度按 C**：W = max(1, ⌊C_full ÷ 单次尝试成本⌋)，不超过 `--workers`（`arms.bn_width`，按毫美元整数算）。
   单次尝试成本取**同一题 baseline 臂的读数**（collect 出的 `summary.md` 里该题 baseline 的平均成本），由 `--unit-usd` 给出。
   所以**同一题必须先跑 baseline**，再跑 bn；真题 bn 给了预算却没给 `--unit-usd` 时拒跑。
   宽度在开跑前定死，此后各轮仍受上一节的收窄规则约束（剩余不够分就收窄或停）。`meta.arm` 记 `workers`（定下的宽度）
   与 `unit_usd`。
3. **难题档加跑 E**：题集里难题档抽几道，每臂再跑 0.5、1、2 × C_full 三个预算点，比解题率对成本的曲线。三个点各是
   一次普通运行（`--budget-usd` 分别取三个值），读数里按预算点分组。

为什么要 C：按 A 均分时，易题上 Bn 全员饥饿。q1 上单次瘦基线尝试约 0.011 美元，C_full 约 0.016 美元；三个 Worker
均分后每人约 0.005，不够一次完整尝试，量到的是“把钱拆成三份值不值”，不是“共享笔记有没有价值”。按 C，q1 上 W = 1，
Bn 退化成单线程（Bk 加一份给自己看的笔记）；只在 C_full 付得起几次完整尝试的难题上才展开。代价是易题上 Bn 与 Bk
几乎没有区别，笔记的价值只在难题档读得出来。

当时考虑过、没有采用的：B（每个 Worker 各给 C_full，Bn 花得多，R 的分母不再统一）；D（W 取 full 在同一题上实际并发的
会话数，要先从 full 的事件日志里读出来，且随题变）。裁定前的 bn 读数按 A 加第一轮开满跑，`meta.arm.widths` 记了每轮宽度，
可按新口径重新解读。

## 两臂环境对等（baseline 的沙箱）

M1 第一批读数里 baseline 三次全败、full 三次全解，原因不是能力差距：baseline 的 CLI 在宿主上跑，
解析不了题目容器的名字；原生工具面里也没有 Bash；提示没说要把答案写进 answer.txt。三处都已修，见 `src/paoding_eval/box.py`。

- **网络**：baseline 借执行层建沙箱（`compile_spec` + `DockerExecutor.launch`，风险上限 r1、r2 不批准），
  与 full 里执行容器面对的是同一套东西：内部网络，每台授权主机一个出站闸门，只放行 scope 里 actions 含 connect
  的 host:port。授权外的端口、外网都连不上（`tests/test_box.py`）。闸门的逐连接记录写到 `log_dir/gate.jsonl`。
- **计量**：沙箱网络上放一个端点中继（别名 `pd-endpoints`），CLI 经它连宿主回环上的端点代理，计量与 full 同一套（红线 5）。
  Linux 上中继走挂进去的 Unix 套接字；macOS（Docker Desktop）上 Unix 套接字挂不进容器，中继另接默认网桥、经
  `host.docker.internal` 连宿主（`--transport tcp`，按平台自动选）。tcp 通路本仓库的 CI 上没有验证过，第一次在 macOS 上跑时请留意。
- **工具集**：沙箱镜像 = full 的执行层基础镜像（`bases.basic`）+ CLI，见 `images/cli/Dockerfile`。两臂能用的命令因此相同。
- **提示**：题面后加一句交付方式（`spec.py` 的 `DELIVERY`）；full 里同一件事由 `claim_done` 承担。
- **前提**：与 full 相同，题目容器的容器名要等于 scope 里的主机名（如 scope 写 `q1:8080`，容器就叫 `q1`）。

真题 baseline 不给 `--image` 时直接拒跑：在宿主上跑的 baseline 量到的是网络差异。

## 记录格式（每条运行一条）

```json
{"mode": "full", "problem": "q1-login", "run": 1, "model": "deepseek-chat",
 "duration_s": 42, "terminal": "solved", "cost_usd": 0.011, "events": 33,
 "log_dir": "runs/20261118T100000Z-full-q1-login-1/"}
```

`mode` 取 `baseline | full | bk | bn`。`terminal` 取 `solved | unsolved | failed`（failed：CLI 出错、超时，或全栈没跑到终态）。`log_dir` 是
`<产物根目录名>/<时间戳>-<模式>-<题目>-<次>/`，产物根缺省 `runs/`。目录里有 `record.json`，以及 baseline 的
`cli.stream-json`、`workspace/`、`gate.jsonl`，full 的 `stack.log`、`events.json`、`home/`。

每个运行目录另有 `meta.json`（不改 record 的字段）：运行器提交号（`runner_commit`，工作树有改动时带 `-dirty`）、
题目清单摘要（`manifest`，去掉 answer 后的 sha256 前 16 位）、baseline 的沙箱镜像与工具面、闸门上接通的连接数。

## 读数入库

一批运行跑完后，把原始记录收进仓库（只拷 record.json 与 meta.json，两者都不含答案与密钥）：

```
uv run python -m paoding_eval collect --out runs --into docs/m1/readings/<日期>-<批次>/records
```

每条运行一个 `<运行目录名>.json`，外加 `summary.md`（按题目与模式汇总：解出数、平均耗时与成本、是否沙箱、
运行器提交、清单摘要）。读数文档引用这张表；修正读数时写明前一版错在哪里。

## 原形适配（`src/paoding_eval/yuanxing.py`；现行设计 6.3、6.4）

把参照智能体的命令行程序当作原形臂来跑。它是量具：只起参照程序、读回它的产出与代理那本账，不改适配层，不碰引擎。

- **隔离**用模型容器那一套（`paoding_adapter.contract.ContainerLauncher`）：每个题次一张内部网络并且隔离网关，网络上
  只有端点中继，容器里只有任务令牌；挂进去的只有快照的一份副本、其中一个空的输出目录、一个全新的主目录。隔离网关
  建不出来就拒跑。每个题次起参照程序之前先在同一张网络上跑连通探针（`yuanxing_probe.py`）：中继必须连得上，外部
  地址与宿主地址必须都连不上，结果记进这个题次的记录。
- **启动方式**：打印模式、流式的机器可读输出、模型钉在启动参数里、哪一层配置都不读、文件工具不出工作目录、不带
  技能与命令、工具服务只认一份空的、工具白名单是读文件、两样检索、写文件。**不用程序的最小模式**：`HELP_VERSION`
  这一版在最小模式下会把白名单削到只剩读文件，写不出回答。不用最小模式的后果是程序照它本来的样子读快照里的项目
  说明文件，内置的插件名单也在；这属于「原形按它本来的样子运行」。程序在启动事件里自己报带了哪些工具、工具服务、
  技能、命令，适配逐次读回（`surface`）：有白名单之外的工具、任何工具服务、技能或命令，或者读不到启动事件，
  「从干净状态开始」那一条不打勾。
- **模型与用量**只认代理那本账：这个题次有一次调用读回的模型标识不是登记的那个，记 `model_mismatch`；用量四个数从
  这本账里加出来，程序自己导出的数只记下作对照。
- **一个题次的结局**：`ok`、`no_answer`（跑完了没写回答）、`failed`、`model_mismatch`、`timeout`。条件不具备（隔离建
  不出来、探针连得上不该连的地方、采样参数设不了）是拒跑，不产生记录。
- **冒烟**跑两个题次，把 6.3 的六条逐条打勾，写出冒烟记录；`ready` 说它够不够格。登记批次的那一头
  （`liangju/pici.py`）照同样的规矩另核一遍，两边由 `tests/integration/test_yuanxing_smoke_agree.py` 对齐。
- **替身**（`--stand-in`，`yuanxing_standin.py`）不生成任何内容，只把这条链接通，测试与 CI 用；它的记录不算数。

```bash
docker build -t paoding-cli --build-arg CLAUDE_CODE_VERSION=<版本> eval/images/cli     # 装有参照程序与 python3 的镜像
python -m paoding_eval.yuanxing version                                               # 这一版适配的标识
python -m paoding_eval.yuanxing smoke --image paoding-cli --model <模型> --readback <应读回的模型标识> \
    --snapshot <快照目录> --question-file <一道开发题的题面> --upstream <上游地址> --key-env <放密钥的环境变量名> \
    --out <冒烟记录>
python -m paoding_eval.yuanxing smoke --stand-in --image python:3.12-slim --model m --snapshot <目录> \
    --question-file <文件> --out <记录>                                                # 没有真模型时把链接通
```

真程序的冒烟要真模型与装有参照程序的镜像，由 cz 在自己的机器上跑；仓库里的测试用替身在真容器里跑通整条链。

## 原形臂“能力完整”一档（`src/paoding_eval/yuanxing_full.py`；执行模型重做 17 §7.6、§15.3）

上面那一档只给读文件、检索、写文件，量的是「同一个模型、同一批材料」。这一档反过来：参照程序照它本来的样子、在一个
什么都不缺的环境里跑一道题，命令执行与文件工具全开，容器里是管理员身份，够得到题面写明的服务。它回答的问题是外壳在
加分还是在减分。两档的记录分开：这一档的 `kind` 是 `yuanxing-full-run`，适配标识以 `yxf-` 开头，不与另一档混读。
它同样是量具：只起参照程序、读回它的流水与代理那本账，不碰引擎，不挂焚决的任何工具。

同条件靠环境保证。下面每一条都在参照程序起来**之前**摆好并且探过，有一样不对就拒跑，不产生记录：

- **网络**：每个题次一张内部网络并且隔离网关，上面只有一个转发层（`yuanxing_forward.py`，只用标准库）。转发层只听
  写明的口，每个口只通向写明的一处：模型端点代理、`--allow` 给的平台服务、`--allow-range` 给的实例口段（平台每起一次
  实例换一个口，所以放行的是一段，各口转到上游的同一个口）。没写的口没人听：公网、那台电脑上别的服务、焚决自己的
  口都够不到。转发层不看内容，不持有任何密钥或令牌。
- **起跑前放行**：模型端点、平台服务、实例口段三样都在参照程序起来之前通了；记录的 `allowed` 一栏带着放行的时刻与
  `before_start`。放行的服务在起跑时没有在听，拒跑（不是跑到一半才发现连不上）。
- **起跑前探针**（`yuanxing_probe.py`，在同一张网络、同一个镜像里跑）：模型端点与每个放行的服务必须**通到上游**
  （转发层在听而上游没通，连接会被立刻关掉，不算通）；实例口段里临时听一个口，必须连得上；外部地址、宿主的各个
  地址、转发层上没放行的口必须都连不上。逐条结果记在 `isolation.probes`。做对照的那个没放行的口由这一档自己
  从一个固定的低段起找（跳过放行的口与口段），不用系统给的临时口：有的系统临时口顺着发，整段落在放行的实例
  口段里。同一类里指向同一个地址的目标只连一次（按地址比，不按写法比），并掉的写法记在留下那一行的 `same` 里。
- **联网搜索与网页抓取关掉**。这两样在模型端点那一头执行，网络关着也拦不住，所以查三道：启动参数里没有关掉它们的
  那一项，拒跑；参照程序起来后报的第一件事是它带了哪些工具，里面还有这两样，当场停掉并拒跑；流水里出现了这两样的
  调用，这个题次记 `unclean`，不算数。
- **容器**：管理员身份，只留七项能力（改属主、越过文件权限、改他人文件、保留特殊权限位、切换用户与组、发信号），
  不许再提权；工作目录是容器里的一个空目录，宿主的东西只有探针脚本一个文件只读挂进去。任务令牌只按名字传进去，不出现在命令行里；真实
  密钥留在代理进程里。

模型钉在启动参数里，用量与模型标识只取代理那本账，题预算由代理把关（到顶即拒），这三样与另一档相同。给参照程序的
话是题面原话，一个字不加。

**一个题次的结局**：`ok`、`failed`、`model_mismatch`、`timeout`（到了平台限时，容器被停掉）、`unclean`（流水里有联网
搜索或网页抓取的调用）。导出在 `<--out>/<题次号>/`：`run.json`（记录）、`transcript.jsonl`（参照程序的流水，原样）、
`probe.json`、`stderr.log`。流水交给摩擦分类的尺子读（`python -m liangju.moca … --web-forbidden`），尺子自己再数一遍
联网那一类，与这里的 `web.calls` 对得上才算。

```bash
docker build -t paoding-cli-full --build-arg BASE=<能力完整的镜像> --build-arg CLAUDE_CODE_VERSION=<版本> \
    eval/images/cli-full                                                # 能力完整的镜像加上参照程序；这一层不装任何库
python -m paoding_eval.yuanxing_full version                            # 这一档适配的标识
python -m paoding_eval.yuanxing_full probe --image paoding-cli-full --out <目录> \
    --allow <名字>:<端口> --allow-range <名字>:<低>-<高>                 # 只摆环境、跑探针，不起参照程序，不花钱
python -m paoding_eval.yuanxing_full run --image paoding-cli-full --model <模型> --readback <应读回的模型标识> \
    --question-file <题面> --upstream <上游地址> --key-env <放密钥的环境变量名> \
    --cap-usd-milli <题预算> --timeout-s <平台限时> \
    --allow <名字>:<端口> --allow-range <名字>:<低>-<高> --out <存放导出的目录>
python -m paoding_eval.yuanxing_full probe --stand-in --image python:3.12-slim --out <目录>   # 没有真模型时把链接通
```

`<名字>` 是题面里写的主机名，参照程序在容器里就用它；它指向转发层，转发层再转到上游。上游缺省是这台电脑，在别处的
服务写成 `<名字>:<端口>=<上游主机>:<端口>`。题预算与平台限时没有缺省值：两臂要同预算、同限时，必须写明。

两点要留意：

- **Linux 上放行的本机服务要听在容器网桥够得到的地址上**（不是只听回环）。macOS 上 Docker 把宿主的回环转给容器，
  没有这个差别。服务听在回环上时，起跑前的探针会报那个服务「没通到上游」并拒跑。
- `--disallowedTools`、`--dangerously-skip-permissions` 与环境变量 `IS_SANDBOX` 三个名字是照参照程序的用法写的，还没有
  拿 `HELP_VERSION` 那一版的帮助逐字核过。名字不对时后果是拒跑而不是悄悄放过：启动事件里还带着那两样工具就当场停掉。
  第一次真跑之前先用 `claude --help` 核一遍。

仓库里的测试（`tests/test_yuanxing_full.py`）用替身在真容器里把整条链跑通：放行与没放行的口、启动事件里工具没关掉、
流水里有联网调用、模型标识不对、超时、失败、服务没起来。真程序的那一遍要真模型，由 cz 在自己的机器上跑。

## 用法

```
uv run python -m paoding_eval baseline --dryrun                                  # 干跑，无 Docker、无密钥
docker build -t paoding-cli eval/images/cli                                      # baseline 的沙箱镜像（一次）
uv run python -m paoding_eval baseline --problem eval/problems.d/<题>.yaml --image paoding-cli \
    --program claude --upstream https://api.deepseek.com/anthropic \
    --api-key-env DEEPSEEK_API_KEY --model deepseek-chat --run 1
uv run python -m paoding_eval bk --problem eval/problems.d/<题>.yaml --image paoding-cli \
    --program claude --upstream … --api-key-env … --model … --budget-usd <full 臂每题成本> --run 1
uv run python -m paoding_eval bn  …同上… --budget-usd <full 臂每题成本> --unit-usd <同题 baseline 平均成本> --run 1
uv run python -m paoding_eval full --problem eval/problems.d/<题>.yaml --config <栈配置.yaml> --run 1
```

题目清单的字段见 `src/paoding_eval/spec.py` 与 `problems.d/TEMPLATE.yaml`。答案由启动题目容器的一方填写，填了答案的清单不入库。

## 依赖

`paoding_graph.contract`、`paoding_adapter.contract`、`paoding_executor.contract`（baseline 的沙箱）。full 模式以子进程起 `scripts/run.py`，经 HTTP 与图服务说话。
