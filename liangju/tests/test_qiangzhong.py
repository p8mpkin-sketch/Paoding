"""墙钟调用点：认得出各类读墙钟的地方，按清单只许减不许加，用途只认四种。"""

import shutil

import lj_rig  # noqa: F401  把仓库根放进导入路径
import pytest

from liangju import qiangzhong
from liangju.common import read_json, write_json

ENGINE = "fenjue/src/paoding_fenjue/engine"
DRIVER = "adapter/src/paoding_adapter"
BASELINE = qiangzhong.ROOT / "liangju" / "baseline" / "qiangzhong.json"
CI_STEP = "python -m liangju.qiangzhong --check liangju/baseline/qiangzhong.json"

SAMPLE = """\
import time
import threading
import datetime as dt
from time import perf_counter as pc
from datetime import datetime


class Config:
    clock = time.monotonic


def _elapsed(eng):
    return eng.cfg.clock() - eng.t0


def _later(eng):
    return round(_elapsed(eng), 1)


def run(eng, sock, opener, sleep=time.sleep):
    t0 = time.time()
    a = pc()
    b = datetime.now()
    c = dt.date.today()
    stamp = time.strftime("%Y")
    fixed = time.gmtime(12)
    sleep(1)
    if _later(eng) > 5:
        pass
    threading.Timer(3, print).start()
    sock.settimeout(2)
    opener.open("u", timeout=4)
    return t0, a, b, c, stamp, fixed


def inner(clock=time.monotonic):
    def go():
        return clock()
    return go
"""


def tree(tmp, extra=""):
    (tmp / ENGINE).mkdir(parents=True)
    (tmp / DRIVER).mkdir(parents=True)
    (tmp / ENGINE / "a.py").write_text(SAMPLE + extra, encoding="utf-8")
    (tmp / DRIVER / "tunshi_x.py").write_text("def f(x):\n    return x.exec('ls', timeout_s=9)\n", encoding="utf-8")
    (tmp / DRIVER / "other.py").write_text("import time\nT = time.time()\n", encoding="utf-8")  # 不在范围里
    return tmp


def sites(root):
    return {(s["where"], s["what"]): s["n"] for s in qiangzhong.scan(root)}


def test_finds_every_kind_and_nothing_else(tmp_path):
    got = sites(tree(tmp_path))
    assert got == {
        ("Config", "time.monotonic"): 1,
        ("_elapsed", "eng.cfg.clock()"): 1,
        ("_later", "_elapsed()"): 1,  # 派生：返回值里含墙钟
        ("run", "time.time()"): 1,
        ("run", "time.perf_counter()"): 1,  # from time import perf_counter as pc
        ("run", "datetime.datetime.now()"): 1,
        ("run", "datetime.date.today()"): 1,
        ("run", "time.strftime()"): 1,  # 不带时间参数，读的是现在
        ("run", "_later()"): 1,  # 派生的派生
        ("run", "threading.Timer()"): 1,
        ("run", ".settimeout()"): 1,
        ("run", "timeout="): 1,
        ("inner（缺省值）", "time.monotonic"): 1,
        ("inner.go", "clock()"): 1,
        ("f", "timeout_s="): 1,
    }
    # 不算的：sleep、time.gmtime(12)、引用 time.sleep 当缺省值、范围外的文件


def test_check_only_allows_shrinking(tmp_path):
    root = tree(tmp_path / "a")
    base = qiangzhong.listing(qiangzhong.scan(root))
    assert {s["purpose"] for s in base["sites"]} == {qiangzhong.UNLABELED}
    bad, _ = qiangzhong.check(qiangzhong.scan(root), base)
    assert bad and all("用途不合规" in b for b in bad)  # 没标用途的清单不过
    for s in base["sites"]:
        s["purpose"] = "读数"
    assert qiangzhong.check(qiangzhong.scan(root), base) == ([], [])

    more = qiangzhong.scan(tree(tmp_path / "b", "\n\ndef late():\n    return time.monotonic() > 3\n"))
    bad, _ = qiangzhong.check(more, base)
    assert len(bad) == 1 and "清单之外" in bad[0] and "late" in bad[0] and "time.monotonic()" in bad[0]

    twice = [dict(s, n=s["n"] + 1, lines=[1, 2]) if s["what"] == "time.time()" else s for s in qiangzhong.scan(root)]
    bad, _ = qiangzhong.check(twice, base)
    assert len(bad) == 1 and "比清单多了" in bad[0]

    fewer = [s for s in qiangzhong.scan(root) if s["what"] != "threading.Timer()"]
    bad, notes = qiangzhong.check(fewer, base)
    assert bad == [] and len(notes) == 1 and "可以从清单里删" in notes[0]  # 少了不报，只提示

    assert "不能比" in qiangzhong.check(fewer, {**base, "rule": "0"})[0][0]
    dup = {**base, "sites": [*base["sites"], base["sites"][0]]}
    assert any("写了两遍" in b for b in qiangzhong.check(qiangzhong.scan(root), dup)[0])


def test_write_keeps_labels_of_the_same_site(tmp_path):
    root = tree(tmp_path)
    out = tmp_path / "list.json"
    assert qiangzhong.main(["--root", str(root), "--write", str(out)]) == 0
    doc = read_json(out)
    doc["sites"][0].update(purpose="看门狗", note="说明")
    write_json(out, doc)
    assert qiangzhong.main(["--root", str(root), "--write", str(out)]) == 0
    again = read_json(out)
    assert again["sites"][0]["purpose"] == "看门狗" and again["sites"][0]["note"] == "说明"
    assert all(s["purpose"] == qiangzhong.UNLABELED for s in again["sites"][1:])


def test_committed_listing_matches_the_engine_now():
    """提交的清单：现在的引擎一处不多；少的只许是预先列进来、等 K2a 加的看门狗那一处。每处都标了合规的用途与说明。"""
    base = read_json(BASELINE)
    assert base["rule"] == qiangzhong.RULE
    bad, notes = qiangzhong.check(qiangzhong.scan(), base)
    ahead = [s for s in base["sites"] if s["note"].startswith("K2a 加")]
    assert [(s["where"], s["purpose"]) for s in ahead] == [("watchdog", "看门狗")]
    assert bad == [] and all("watchdog" in n for n in notes) and len(notes) <= 1
    assert all(s["purpose"] in qiangzhong.PURPOSES and s["note"] for s in base["sites"])


def test_committed_listing_names_the_two_wall_clock_lines_as_truncation():
    """按墙钟截断内容的，现在只有 15 第 8.2 节说的那两条。K2a 之后它们只在回退开关后面；撤开关时这里该是零处。"""
    base = read_json(BASELINE)
    cut = sorted((s["file"].rsplit("/", 1)[-1], s["where"]) for s in base["sites"] if s["purpose"] == "截断")
    assert cut == [("qled.py", "answer_phase.run_round"), ("qled.py", "read_phase")]


def test_ci_runs_the_check_against_the_committed_listing():
    ci = (qiangzhong.ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = next(b for b in ci.split("      - name: ") if CI_STEP in b)
    assert "if:" not in step
    assert qiangzhong.main(["--check", str(BASELINE)]) == 0


@pytest.mark.parametrize(
    ("rel", "added", "what"),
    [
        (f"{ENGINE}/qled.py", "\n\ndef _selftest_late(eng):\n    return _elapsed(eng) > 60\n", "_elapsed()"),
        (f"{ENGINE}/run.py", "\n\ndef _selftest_now():\n    return time.monotonic()\n", "time.monotonic()"),
        (f"{DRIVER}/tunshi.py", "\n\ndef _selftest_get(o):\n    return o.open('u', timeout=3)\n", "timeout="),
    ],
)
def test_ci_step_goes_red_when_the_engine_reads_the_clock_somewhere_new(tmp_path, capsys, rel, added, what):
    """变红的自测：把引擎与驱动原样抄一份，加一处读墙钟，同一条命令就非零退出，并说出是哪一处。"""
    shutil.copytree(qiangzhong.ROOT / ENGINE, tmp_path / ENGINE)
    (tmp_path / DRIVER).mkdir(parents=True)
    for p in (qiangzhong.ROOT / DRIVER).glob("tunshi*.py"):
        shutil.copy(p, tmp_path / DRIVER / p.name)
    assert qiangzhong.main(["--root", str(tmp_path), "--check", str(BASELINE)]) == 0
    f = tmp_path / rel
    f.write_text(f.read_text(encoding="utf-8") + added, encoding="utf-8")
    capsys.readouterr()
    assert qiangzhong.main(["--root", str(tmp_path), "--check", str(BASELINE)]) == 1
    err = capsys.readouterr().err
    assert "清单之外的墙钟调用点" in err and "_selftest_" in err and what in err
