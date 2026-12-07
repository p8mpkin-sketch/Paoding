# 原形臂“能力完整”一档的镜像（执行模型重做 17 §15.3）：执行环境的能力完整镜像（17 §6.3 的 full）加上参照程序。
# 两臂的环境因此只差在参照程序本身：它在这里能用的命令与库，与焚决的会话经执行环境能用的一样。
# 这一层不装任何库：装什么由 BASE 那个镜像定（清单在它自己的镜像目录里）。BASE 要是 Debian 系的（与 NODE 同一代），
# 里面要有 python3：起跑前的连通探针用它跑。
#   docker build -t paoding-cli-full --build-arg BASE=<能力完整的镜像> \
#       --build-arg CLAUDE_CODE_VERSION=<版本> eval/images/cli-full      # 版本建议钉成焚决所用的那一版（claude --version）
ARG BASE
ARG NODE=node:22-bookworm-slim
FROM ${NODE} AS node

FROM ${BASE}
ARG CLAUDE_CODE_VERSION=latest
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force \
 && claude --version \
 && python3 --version
