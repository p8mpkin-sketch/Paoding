#!/bin/sh
# 这一版镜像实际装上了什么：基础镜像里的系统、系统包与版本、系统 python 的库与版本。建镜像时跑一次，
# 输出写进 /etc/paoding/full/manifest.txt。
set -eu
echo "# 能力完整的镜像 full 的清单（建镜像时生成）"
echo "[system]"
. /etc/os-release && echo "$PRETTY_NAME"
echo "python $(python3 -c 'import platform; print(platform.python_version())')"
echo "[apt]"
dpkg-query -W -f '${Package}=${Version}\n' | sort
echo "[pip]"
pip list --format=freeze --disable-pip-version-check 2>/dev/null | sort
