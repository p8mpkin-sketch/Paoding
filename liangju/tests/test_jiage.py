"""价表的两种读法：折算一律按高峰价；实际计费按每次调用所在的时段。"""

import json
from datetime import UTC, datetime, timedelta, timezone

import pytest
import yaml
from lj_rig import Fake, attempt, by_marks, by_words, lines_as_claims, make_batch

from liangju import huizong, jiage, mangpan, tici
from liangju.common import Refused, read_jsonl
from liangju.model import Ledger, Turn

PRICES = jiage.load()
M = 1_000_000
ONE = {"input": M, "cached_input": M, "output": M}  # 三样各一百万 token


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def test_the_table_has_both_models_in_both_periods_with_date_and_source():
    raw = yaml.safe_load(jiage.PRICES.read_text(encoding="utf-8"))
    per = raw["periods"]
    assert str(per["fetched"]) == "2026-11-29" and per["source"]
    peak = {
        "deepseek-flash": {"input": 0.30, "output": 1.20, "cache_read": 0.006, "cache_write": 0.30},
        "deepseek-v4-pro": {"input": 1.32, "output": 3.96, "cache_read": 0.044, "cache_write": 1.32},
    }
    for model, row in peak.items():
        assert raw["models"][model] == row  # 代理读的四个价：高峰价
        low = per["off_peak"][model]
        assert low == {k: pytest.approx(v / 2) for k, v in row.items()}  # 低谷是高峰的一半
        assert row["cache_write"] == row["input"] and low["cache_write"] == low["input"]  # 缓存写入按未命中计
    # 代理读的三样原样：版本号、模型表、每个模型四个价
    assert set(raw) == {"version", "models", "periods"}
    assert all(set(r) == {"input", "output", "cache_read", "cache_write"} for r in raw["models"].values())
    for year, days in per["holidays"].items():  # 节假日带年份
        assert isinstance(year, int) and all(str(a)[:4] == str(year) == str(b)[:4] for a, b in days)


@pytest.mark.parametrize(
    ("when", "want"),
    [
        ("2026-11-30T01:00:00", ("peak", True)),  # 周一，北京 09:00
        ("2026-11-30T03:59:59", ("peak", True)),
        ("2026-11-30T04:00:00", ("off_peak", True)),  # 午休
        ("2026-11-30T05:59:59", ("off_peak", True)),
        ("2026-11-30T06:00:00", ("peak", True)),
        ("2026-11-30T09:59:59", ("peak", True)),
        ("2026-11-30T10:00:00", ("off_peak", True)),
        ("2026-11-30T00:59:59", ("off_peak", True)),
        ("2026-11-30T20:00:00", ("off_peak", True)),
        ("2026-11-28T02:00:00", ("off_peak", True)),  # 周六
        ("2026-11-29T07:00:00", ("off_peak", True)),  # 周日
        ("2026-10-01T02:00:00", ("off_peak", True)),  # 国庆节，周四
        ("2026-10-07T07:00:00", ("off_peak", True)),  # 国庆节最后一天
        ("2026-10-08T07:00:00", ("peak", True)),  # 节后第一个工作日
        ("2026-10-10T02:00:00", ("off_peak", True)),  # 调休上班的周六：周末一律低谷
        ("2026-02-23T02:00:00", ("off_peak", True)),  # 春节，周一
        ("2027-06-09T02:00:00", ("off_peak", True)),  # 2027 年端午节，周三
        ("2028-03-01T02:00:00", ("peak", False)),  # 表没有 2028 年：工作日高峰钟点按高峰价，标出来
        ("2028-03-01T05:00:00", ("off_peak", True)),  # 不在高峰钟点：节假日不节假日都是低谷
        ("2028-03-04T02:00:00", ("off_peak", True)),  # 周末一律低谷，用不着节假日表
        ("2025-12-31T02:00:00", ("peak", False)),
    ],
)
def test_which_period_a_moment_falls_in(when, want):
    assert jiage.period(PRICES, at(when)) == want


def test_the_period_goes_by_utc_whatever_zone_the_time_is_given_in():
    beijing = timezone(timedelta(hours=8))
    assert jiage.period(PRICES, datetime(2026, 11, 30, 9, 0, tzinfo=beijing)) == ("peak", True)
    assert jiage.period(PRICES, datetime(2026, 11, 30, 12, 0, tzinfo=beijing)) == ("off_peak", True)
    with pytest.raises(Refused):
        jiage.period(PRICES, datetime(2026, 11, 30, 9, 0))  # 没有时区：不猜


def test_conversion_is_always_at_the_peak_price_whatever_the_hour():
    """用来比、用来判过线的花费：一律按高峰价折算，函数根本不收时刻。"""
    assert jiage.convert_micro(PRICES, "deepseek-flash", ONE) == pytest.approx(0.30 * M + 0.006 * M + 1.20 * M)
    assert jiage.convert(PRICES, "deepseek-v4-pro", ONE) == 1320 + 44 + 3960
    assert tici.convert is jiage.convert and tici.convert_micro is jiage.convert_micro
    with pytest.raises(Refused, match="没有模型"):
        jiage.convert(PRICES, "没有的模型", ONE)


def test_actual_billing_uses_the_price_of_the_period_the_call_fell_in():
    peak, which, covered = jiage.actual_micro(PRICES, "deepseek-flash", ONE, at("2026-11-30T02:00:00"))
    assert (which, covered) == ("peak", True) and peak == pytest.approx(
        jiage.convert_micro(PRICES, "deepseek-flash", ONE)
    )
    low, which, _ = jiage.actual_micro(PRICES, "deepseek-flash", ONE, at("2026-11-30T12:00:00"))
    assert which == "off_peak" and low == pytest.approx(peak / 2)
    got, which, covered = jiage.actual_micro(PRICES, "deepseek-v4-pro", ONE, at("2028-03-01T02:00:00"))
    assert (which, covered) == ("peak", False) and got == pytest.approx((1.32 + 0.044 + 3.96) * M)  # 没覆盖：高峰价
    flat, which, covered = jiage.actual_micro(PRICES, "claude-haiku-5-5", ONE, at("2026-11-29T12:00:00"))
    assert (which, covered) == ("flat", True) and flat == pytest.approx(
        jiage.convert_micro(PRICES, "claude-haiku-5-5", ONE)
    )


def cost_event(ts: str | None, model="deepseek-flash", **tokens):
    body = {"model": model, "tokens_in": 0, "tokens_cached": 0, "tokens_out": 0, **tokens}
    e = {"kind": "cost", "body": body}
    return e if ts is None else {**e, "ts": int(at(ts).timestamp() * 1000)}


def test_an_attempt_is_converted_at_peak_and_billed_by_period_and_is_not_estimated_without_call_times(tmp_path):
    night = [cost_event("2026-11-30T15:00:00", tokens_out=M), cost_event("2026-11-30T16:00:00", tokens_in=M)]
    day = [cost_event("2026-11-30T02:00:00", tokens_out=M), cost_event("2026-11-30T07:00:00", tokens_in=M)]

    def run(events):
        return tici.from_export(tmp_path, events, {}, None, arm="B", question="q", rep=1, prices=PRICES)

    a, b = run(night), run(day)
    assert a.cost_usd_milli == b.cost_usd_milli == 1200 + 300  # 折算：夜里跑与白天跑一样，都按高峰价
    assert (b.actual_usd_micro, b.actual_calls) == (1_500_000, {"peak": 2, "off_peak": 0, "flat": 0, "uncovered": 0})
    assert (a.actual_usd_micro, a.actual_calls) == (750_000, {"peak": 0, "off_peak": 2, "flat": 0, "uncovered": 0})
    c = run([*day, cost_event(None, tokens_out=5)])  # 有一条计量事件没有时刻：实际计费算不出来，不估
    assert c.cost_usd_milli == 1501 and c.actual_usd_micro is None and c.actual_calls is None
    d = run([cost_event("2028-03-01T02:00:00", tokens_out=M)])
    assert d.actual_usd_micro == 1_200_000 and d.actual_calls["uncovered"] == 1
    tici.save(tmp_path, a)
    (back,) = tici.load_all(tmp_path)
    assert (back.actual_usd_micro, back.actual_calls) == (a.actual_usd_micro, a.actual_calls)


def test_the_tools_own_calls_carry_the_time_and_the_period_they_were_priced_in(tmp_path):
    moments = iter(at(t).timestamp() for t in ("2026-11-30T02:00:00", "2026-11-30T12:00:00", "2028-03-01T02:00:00"))
    ledger = Ledger(tmp_path / "calls.jsonl", jiage.Pricing(PRICES, "deepseek-flash"), clock=lambda: next(moments))
    turn = Turn("", [], {"input": M, "cached_input": 0, "output": 0}, "DeepSeek-V4.1-Flash-1017")
    for _ in range(3):
        ledger.add("段", "盲号", turn)
    rows = read_jsonl(tmp_path / "calls.jsonl")
    assert [(r["at"], r["period"], r["usd_micro_peak"], r["usd_micro"], r.get("uncovered")) for r in rows] == [
        ("2026-11-30T02:00:00+00:00", "peak", 300_000.0, 300_000.0, None),
        ("2026-11-30T12:00:00+00:00", "off_peak", 300_000.0, 150_000.0, None),
        ("2028-03-01T02:00:00+00:00", "peak", 300_000.0, 300_000.0, True),
    ]
    assert jiage.tally(rows) == {
        "calls": 3,
        "converted_usd_milli": 900,
        "actual_usd_milli": 750,
        "by_period": {"peak": 2, "off_peak": 1, "flat": 0},
        "uncovered": 1,
        "unpriced": 0,
        "no_usage": 0,
    }
    # 价表里没有这个模型：标明没有价，两个数都不写；合计算不出来，不估
    other = Ledger(None, jiage.Pricing(PRICES, "别家的模型"), clock=lambda: at("2026-11-30T02:00:00").timestamp())
    other.add("段", "盲号", turn)
    assert other.rows[0]["unpriced"] is True and "usd_micro" not in other.rows[0] and other.rows[0]["at"]
    t = jiage.tally([*rows, *other.rows])
    assert (t["converted_usd_milli"], t["actual_usd_milli"], t["unpriced"]) == (None, None, 1)
    bare = Ledger(None)  # 没给价表的流水：只有时刻
    bare.add("段", "盲号", turn)
    assert "at" in bare.rows[0] and "period" not in bare.rows[0]


def test_the_summary_reports_both_numbers_and_says_which_is_which(tmp_path, monkeypatch):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "k")
    calls = {"peak": 1, "off_peak": 3, "flat": 0, "uncovered": 0}
    atts = [
        attempt("B", "q1", 1, "1: 甲\n2: 乙", cost_usd_milli=40, actual_usd_micro=21_500, actual_calls=calls),
        attempt(
            "B",
            "q1",
            2,
            "1: 甲\n2: 丙",
            cost_usd_milli=60,
            actual_usd_micro=30_100,
            actual_calls={**calls, "uncovered": 1},
        ),
        attempt("B2", "q1", 1, "1: 丁\n2: 乙", cost_usd_milli=50, actual_usd_micro=25_000, actual_calls=calls),
        attempt("B2", "q1", 2, "1: 戊\n2: 乙", cost_usd_milli=50),  # 这个题次没有每次调用的时刻
    ]
    bdir, qpath, jpath = make_batch(tmp_path, atts)
    args = __import__("argparse").Namespace(
        batch=str(bdir), questions=str(qpath), judge=str(jpath), selfcheck=None, jobs=1
    )
    assert mangpan.run_judge(args, Fake(lines_as_claims, by_marks, by_words)) == 0
    doc = huizong.build(bdir, qpath)
    arms = {a["臂"]: a for a in doc["每条臂一组"]}
    conv, act = (
        "花费（毫美元，折算：同一张价表，一律按高峰价，用来比与判过线）",
        "花费（毫美元，实际计费：每次调用按它所在时段的价，另报、不进门）",
    )
    assert arms["B"][conv]["合计"] == 100 and arms["B2"][conv]["合计"] == 100
    assert arms["B"][act] == {
        "合计": 52,  # 51.6 毫美元，向上取整
        "各时段的调用次数": {"高峰": 2, "低谷": 6, "不分时段": 0},
        "节假日表没有覆盖到、按高峰价算的调用次数": 1,
    }
    assert arms["B2"][act] == huizong.NO_ACTUAL  # 有一个题次算不出来：写明算不出来，不估
    own = doc["量具自检"]["盲判自己的调用花费"]
    assert own["调用次数"] > 0 and "算不出来" in own["折算（毫美元，一律按高峰价）"]  # 假盲判的模型不在价表里
    assert "有 1 次调用落在工作日的高峰钟点" in doc["量具自检"]["价表的节假日没有覆盖到的调用"]
    text = "\n".join(huizong.render(doc))
    assert "折算" in text and "实际计费" in text
    json.dumps(doc, ensure_ascii=False)
