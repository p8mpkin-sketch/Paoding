"""镜像登记（scripts/image_registry.py；变更表 006 第十七节）。容器服务换成替身，不需要 Docker；
真镜像上的那一条在 test_image_full_open.py。"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from image_registry import DEFAULT_BASES, Images, note_of  # noqa: E402

ID = "sha256:" + "1f" * 32
NEW = "sha256:" + "2e" * 32
LISTING = """[system]
Debian GNU/Linux 13 (trixie)
python 3.12.12
[apt]
# 编译与构建
build-essential
git

[pip]
# 密码学
pycryptodome
z3-solver  # 约束求解
"""


class Docker:
    """容器服务的替身：images 是名字 → Id；files 是 Id → 镜像里那份清单（没有的镜像没有清单文件）。"""

    def __init__(self, images=None, files=None):
        self.images = dict(images or {})
        self.files = dict(files or {})
        self.calls: list[list[str]] = []
        self.broken = False

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if argv[1:3] == ["image", "inspect"]:
            ref = argv[-1]
            iid = self.images.get(ref) or (ref if ref in self.images.values() else None)
            return subprocess.CompletedProcess(argv, 0 if iid else 1, f"{iid}\n" if iid else "", "")
        assert argv[1] == "run" and "--network" in argv and argv[argv.index("--network") + 1] == "none"
        if self.broken:
            return subprocess.CompletedProcess(argv, 125, "", "boom")
        return subprocess.CompletedProcess(argv, 0, self.files.get(argv[argv.index("sh") + 1], ""), "")


def test_the_list_in_the_image_becomes_one_sentence():
    assert note_of(LISTING) == (
        "Debian GNU/Linux 13 (trixie)、python 3.12.12；系统包 build-essential、git；"
        "装进系统 python 的库 pycryptodome、z3-solver"
    )
    assert note_of("") == "" and note_of("[system]\n[apt]\n[pip]\n") == ""


def test_a_run_to_completion_task_opens_on_the_digest_the_image_has_now():
    d = Docker({"paoding-full:1": ID})
    im = Images(DEFAULT_BASES, run=d, ttl_s=0)
    assert im.continuous_env() == {"base": "full", "baseline_ref": f"full@{ID}"}
    assert im.state == {"base": "full", "image": "paoding-full:1", "digest": ID}
    d.images["paoding-full:1"] = NEW  # 重新建了一版：之后开的题记新的摘要
    assert im.continuous_env() == {"base": "full", "baseline_ref": f"full@{NEW}"}


def test_without_the_image_it_opens_on_the_template_and_says_so_once(caplog):
    d = Docker()
    im = Images(DEFAULT_BASES, run=d, ttl_s=0)
    with caplog.at_level(logging.WARNING, logger="stack"):
        assert im.continuous_env() is None and im.continuous_env() is None
    assert im.state == {"base": "full", "image": "paoding-full:1", "missing": True, "using": "basic"}
    (rec,) = caplog.records  # 状态变了才记
    assert "没有这个镜像" in rec.getMessage() and "executor.continuous_base: basic" in rec.getMessage()
    d.images["paoding-full:1"] = ID  # 建好之后下一次起草就用上，不用重启
    assert im.continuous_env() == {"base": "full", "baseline_ref": f"full@{ID}"}


def test_rolled_back_to_basic_it_never_asks_the_container_service():
    d = Docker({"paoding-full:1": ID})
    im = Images(DEFAULT_BASES, "basic", run=d, ttl_s=0)
    assert im.continuous_env() is None and im.state == {"base": "basic"} and d.calls == []


def test_repeated_questions_within_a_few_seconds_ask_once():
    d = Docker({"paoding-full:1": ID})
    im = Images(DEFAULT_BASES, run=d, ttl_s=60)
    assert im.continuous_env() == im.continuous_env() == im.continuous_env()
    assert len(d.calls) == 1


def test_an_id_without_the_prefix_is_still_read_as_a_digest():
    im = Images(DEFAULT_BASES, run=Docker({"paoding-full:1": "1f" * 32}), ttl_s=0)
    assert im.continuous_env() == {"base": "full", "baseline_ref": f"full@{ID}"}


def test_an_unregistered_base_is_refused():
    with pytest.raises(ValueError, match="executor.continuous_base"):
        Images(DEFAULT_BASES, "math")


def test_the_note_is_read_from_the_image_that_actually_starts_and_kept_per_image():
    d = Docker({"paoding-full:1": ID, "python:3.12-slim": NEW}, {ID: LISTING})
    im = Images(DEFAULT_BASES, run=d)
    assert im.note(ID).startswith("Debian GNU/Linux 13 (trixie)")
    assert im.note(ID) == im.note("paoding-full:1")  # 名字先换成 Id，同一个镜像只读一次
    assert sum(c[1] == "run" for c in d.calls) == 1
    assert im.note("python:3.12-slim") == ""  # 没有清单文件的镜像不写
    assert im.note("nope:1") == ""  # 不在的镜像不写


def test_a_note_that_cannot_be_read_is_not_remembered():
    d = Docker({"paoding-full:1": ID}, {ID: LISTING})
    d.broken = True
    im = Images(DEFAULT_BASES, run=d)
    assert im.note(ID) == ""
    d.broken = False  # 下一次再读
    assert im.note(ID).endswith("z3-solver")
