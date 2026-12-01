# 出口网关的镜像（执行模型重做 17 §7.2）。只要两样：python3（网关程序只用标准库，源码由执行层经
# `python3 -c` 传入，不烤进镜像）与 nft。基础镜像与执行层测试用的是同一个，层是共用的。
#
#   docker build -t paoding-gateway:1 - < executor/src/paoding_executor/gateway.Dockerfile
#
# 不要构建上下文（从标准输入给），所以放在哪个目录都一样；与网关程序 egress.py 放在一起。
#
# 换了内容就把标签的数字加一，并改 `paoding_executor.taskenv.GATEWAY_IMAGE`。
FROM python:3.12-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends nftables \
    && rm -rf /var/lib/apt/lists/* \
    && nft --version
