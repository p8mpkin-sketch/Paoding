"""进化读数在组装根里的接线（GET /v1/evolution，焚决 04 §7）：只读；题按开题时记下的功法分组、分臂。不需要 Docker。"""

from __future__ import annotations

import json
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "e2e"))

from drive import call, open_problem  # noqa: E402
from stack import Stack, StackConfig  # noqa: E402

from paoding_fenjue.contract import for_problem, gongfa  # noqa: E402


@pytest.fixture
def stack(tmp_path):
    s = Stack(StackConfig.load(tmp_path / "home", port=0, executor="none"))
    url = s.http.serve()
    yield s, url
    s.http.close()


def test_evolution_reads_the_gongfa_dossiers_and_the_tasks(stack):
    s, url = stack
    assert open_problem(url, s.human_token, "p1")["ok"]
    out = call(url, "/v1/evolution")
    live = gongfa()
    assert out["current"]["digest"] == live["digest"] and out["as_of"] == s.graph.state["seq"]
    assert out["history"][-1]["dossier"] == "001" and out["outcomes"]["huolian"] >= 1
    [v] = [v for v in out["versions"] if v["digest"] == live["digest"]]
    assert v["tasks"] == 1 and v["open"] == 1 and v["current"]
    [h] = [h for h in out["holdout"] if h["slot"] == "H6"]
    side = "held" if for_problem(s.graph.state["problems"]["p1"]).in_holdout("p1", "H6") else "main"
    assert h[side]["tasks"] == 1 and h["live"]
    with pytest.raises(urllib.error.HTTPError):
        call(url, "/v1/evolution", {"x": 1}, token=s.human_token)  # 只读


def _record():
    """一份最小的试火记录原件：两条臂、两道题、各跑一次（形状照 liangju.shihuotai.build_record）。"""
    items = [
        {"arm": arm, "q": q, "run": 1, "passed": ok, "cost_usd_milli": c, "task": f"{arm}/{q}/1", "log_head": "h"}
        for arm, q, ok, c in (
            ("B", "q1", True, 100),
            ("B", "q2", False, 120),
            ("F", "q1", True, 90),
            ("F", "q2", True, 95),
        )
    ]
    return {
        "plan_hash": "b" * 64,
        "purpose": "判定",
        "status": "complete",
        "arms": {
            "B": {"model": "m-1", "version": "v1", "digest": "g" * 64},
            "F": {"model": "m-1", "version": "v1", "digest": ""},
        },
        "questions": {"set": "留出集", "digest": "q" * 64},
        "judge": {"model": "j-1", "version": "v1", "prompts": "p" * 64},
        "items": items,
        "readings": {},
        "cost": {"total_usd_milli": 405},
        "reuse": [],
        "bench": "st-0123456789abcdef",
    }


def test_trial_record_originals_are_read_from_the_local_dir_and_checked_against_the_dossier(tmp_path, monkeypatch):
    """试火记录与结局的只读页（18 U4）：原件只从本机目录读（异议 2 甲），核过炼档里记的哈希才给；应答里不写目录。"""
    import stack as stack_mod

    from paoding_fenjue.shihuo import digest

    record = _record()
    ds = tmp_path / "dossiers"
    ds.mkdir()
    base = json.loads((ROOT / "docs/design/fenjue/dossiers/001-replayable-live.json").read_text(encoding="utf-8"))
    (ds / "001-replayable-live.json").write_text(json.dumps(base), encoding="utf-8")
    trial = {"hash": digest(record), "plan_hash": "b" * 64, "items": 4, "cost_usd_milli": 405}
    (ds / "003-x.json").write_text(
        json.dumps({**base, "dossier": "003", "name": "x", "trial_record": trial}), encoding="utf-8"
    )
    monkeypatch.setattr(stack_mod, "DOSSIERS", ds)
    where = tmp_path / "records"

    def serve(cfg_dir):
        s = Stack(StackConfig.load(tmp_path / "home", port=0, executor="none", trial_records_dir=cfg_dir))
        return s, s.http.serve()

    s, url = serve(None)
    try:
        assert call(url, "/v1/evolution/records/001")["state"] == "no_trial"
        assert call(url, "/v1/evolution/records/003")["state"] == "not_configured"
        with pytest.raises(urllib.error.HTTPError) as e:
            call(url, "/v1/evolution/records/009")
        assert e.value.code == 404
    finally:
        s.http.close()

    s, url = serve(where)
    try:
        out = call(url, "/v1/evolution/records/003")
        assert out["state"] == "missing" and str(where) not in json.dumps(out, ensure_ascii=False)
        where.mkdir()
        (where / "003.json").write_text(json.dumps({**record, "status": "aborted"}), encoding="utf-8")
        out = call(url, "/v1/evolution/records/003")
        assert out["state"] == "mismatch" and "record" not in out  # 对不上就不给内容
        (where / "003.json").write_text("{", encoding="utf-8")
        assert call(url, "/v1/evolution/records/003")["state"] == "unreadable"
        (where / "003.json").write_text(json.dumps(record), encoding="utf-8")
        out = call(url, "/v1/evolution/records/003")
        assert out["state"] == "ok"
        r = out["record"]
        assert [(a["arm"], a["attempts"], a["passed"], a["cost_usd_milli"]) for a in r["arms"]] == [
            ("B", 2, 1, 220),
            ("F", 2, 2, 185),
        ]
        assert r["arms"][1]["digest"] is None and r["judge"] == {"model": "j-1", "version": "v1"}
        assert r["items"][0] == {"arm": "B", "q": "q1", "run": 1, "passed": True, "cost_usd_milli": 100}
        assert str(where) not in json.dumps(out, ensure_ascii=False)
    finally:
        s.http.close()


def test_trial_records_dir_may_not_be_inside_the_repo(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"trial_records_dir: {ROOT / 'docs'}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="不进仓库"):
        StackConfig.load(tmp_path / "home", cfg)
    cfg.write_text(f"trial_records_dir: {tmp_path / 'r'}\n", encoding="utf-8")
    assert StackConfig.load(tmp_path / "home", cfg).trial_records_dir == (tmp_path / "r").resolve()
