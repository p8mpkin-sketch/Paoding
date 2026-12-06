# 能力完整的执行环境镜像 full（执行模型重做 17 §6.3）：做完模型的任务级环境的缺省基础镜像。
# 装什么是数据：apt.txt（系统包）、pip.txt（装进系统 python 的库），一行一个，# 起头的是注释。改清单就是改这两个文件，
# 不改这里。建好之后实际装上的版本写在镜像里的 /etc/paoding/full/manifest.txt（manifest.sh 生成），
# 镜像的摘要连同它一起说明这一版装了什么。
#
#   docker build -t paoding-full:1 scripts/images/full
#
# 组装配置里它缺省就登记成基础规格名 full（executor.bases.full: paoding-full:1），做完模型的题缺省开在它上面，
# 开题时记下这一刻的镜像摘要（executor.continuous_base，写 basic 即撤回；变更表 006 第十七节）。
# 库装在系统 python 里：任务级环境在工作区里建的虚拟环境带 --system-site-packages，看得见它们；
# 智能体 pip 装的落在虚拟环境里（工作区），不动这里装的。
# BASE 要是 Debian 系、带 python3 与 pip 的（执行层的虚拟环境用镜像里的 pip，见 executor/SPEC.md）。
# 缺省是 trixie：z3-solver 近来的版本在 ARM64 上只有要 glibc 2.38 的轮子，bookworm 的 glibc 是 2.36，pip 会退回
# 从源码编译而编不出来（cz 在 ARM64 的电脑上实测）。CI 在两种架构上各建一遍（.github/workflows/image-full.yml）。
ARG BASE=python:3.12-slim-trixie
FROM ${BASE}

COPY apt.txt pip.txt manifest.sh /etc/paoding/full/

RUN set -eux; \
    apt-get update; \
    sed -e 's/#.*//' -e '/^[[:space:]]*$/d' /etc/paoding/full/apt.txt | xargs apt-get install -y --no-install-recommends; \
    rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    sed -e 's/#.*//' -e '/^[[:space:]]*$/d' /etc/paoding/full/pip.txt > /tmp/req.txt; \
    PIP_ROOT_USER_ACTION=ignore pip install --no-cache-dir --disable-pip-version-check -r /tmp/req.txt; \
    rm /tmp/req.txt

RUN sh /etc/paoding/full/manifest.sh > /etc/paoding/full/manifest.txt && cat /etc/paoding/full/manifest.txt

LABEL paoding.image="full"
