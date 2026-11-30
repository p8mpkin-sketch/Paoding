"""价表的两种读法：折算与实际计费（现行设计 6.2）。

价表只有一份（`adapter/config/prices.yaml`），端点代理扣预算读的也是它。分时段计价的模型，表里每个模型的四个价
放的是高峰价，低谷价与时段另放在 `periods` 一栏，只有这里读。

- **折算**（`convert_micro`、`convert`）：用来比、用来判过线的花费。一律按表里那四个价（高峰价）算，不看这次
  调用是几点发生的。各臂在不同钟点跑也能比；低谷时段跑出来的便宜，不会让「在预算内完成」变松。
- **实际计费**（`actual_micro`）：另报的读数。每一次调用按它发生的时刻所在时段的单价算，并回这次按哪个时段
  算的。没有调用时刻就算不出来，不估。

时段怎么定（`period`）：周末一律低谷，不管是不是调休的上班日；工作日不在高峰钟点里的是低谷；工作日落在高峰钟点
里的，那一天是表里的节假日就是低谷，否则是高峰。节假日表按年份放：某一年不在表里，就是表没有覆盖到，那一年
工作日高峰钟点里的调用按高峰价算，并标出来（`covered` 是假），汇总里报一句。
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import yaml

from liangju.common import Refused

ROOT = Path(__file__).resolve().parents[1]
PRICES = ROOT / "adapter" / "config" / "prices.yaml"
PEAK, OFF_PEAK, FLAT = "peak", "off_peak", "flat"  # FLAT：这个模型不分时段，全天一个价
PERIOD_ZH = {PEAK: "高峰", OFF_PEAK: "低谷", FLAT: "不分时段"}


def load(path: Path | str = PRICES) -> dict[str, Any]:
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("models"), dict) or not doc.get("version"):
        raise Refused(f"价表 {path} 里要有 version 与 models")
    return doc


def _row(prices: dict[str, Any], model: str) -> dict[str, Any]:
    p = prices["models"].get(model)
    if p is None:
        raise Refused(f"价表 {prices['version']} 里没有模型 {model!r}，先补上这一行再折算")
    return dict(p)


def _cost(p: dict[str, Any], usage: dict[str, int]) -> float:
    return float(usage["input"] * p["input"] + usage["cached_input"] * p["cache_read"] + usage["output"] * p["output"])


def convert_micro(prices: dict[str, Any], model: str, usage: dict[str, int]) -> float:
    """折算（百万分之一美元）：一律按高峰价，不看几点跑的。价表里没有这个模型就拒绝：量具不猜价。"""
    return _cost(_row(prices, model), usage)


def convert(prices: dict[str, Any], model: str, usage: dict[str, int]) -> int:
    """折算成毫美元，向上取整。"""
    return math.ceil(convert_micro(prices, model, usage) / 1000 - 1e-9)


def _day(x: Any) -> date:
    return x if isinstance(x, date) else date.fromisoformat(str(x))


def period(prices: dict[str, Any], when: datetime) -> tuple[str, bool]:
    """一个时刻落在哪个时段。回（`PEAK` 或 `OFF_PEAK`，节假日表有没有覆盖到这一天）。

    高峰钟点是 UTC 的，对应的北京时间与它在同一个日历日，所以星期与节假日都按 UTC 的日期看。"""
    if when.tzinfo is None:
        raise Refused("调用的时刻要带时区")
    table = prices.get("periods") or {}
    utc = when.astimezone(UTC)
    peak = table.get("peak") or {}
    if utc.isoweekday() not in (peak.get("weekdays") or []):
        return OFF_PEAK, True  # 周末一律低谷
    now = utc.time()
    if not any(time.fromisoformat(a) <= now < time.fromisoformat(b) for a, b in peak.get("hours_utc") or []):
        return OFF_PEAK, True
    year = (table.get("holidays") or {}).get(utc.year)
    if year is None:
        return PEAK, False  # 这一年的节假日不在表里：按高峰价算，标出来
    holiday = any(_day(a) <= utc.date() <= _day(b) for a, b in year)
    return (OFF_PEAK if holiday else PEAK), True


def actual_micro(prices: dict[str, Any], model: str, usage: dict[str, int], when: datetime) -> tuple[float, str, bool]:
    """实际计费（百万分之一美元）：按这次调用发生的时刻所在时段的单价。回（金额，按哪个时段算的，表有没有覆盖到）。

    不分时段的模型（`periods.off_peak` 里没有它）全天一个价，时段记作 `FLAT`。"""
    row = _row(prices, model)
    low = ((prices.get("periods") or {}).get("off_peak") or {}).get(model)
    if low is None:
        return _cost(row, usage), FLAT, True
    which, covered = period(prices, when)
    return _cost(low if which == OFF_PEAK else row, usage), which, covered


class Pricing:
    """量具自己发起的调用怎么计价：哪张价表、按哪个模型的行（登记的模型名）。"""

    def __init__(self, prices: dict[str, Any], model: str) -> None:
        self.prices, self.model = prices, model

    def row(self, usage: dict[str, int], when: datetime) -> dict[str, Any]:
        """流水里一次调用的计价栏：折算（高峰价）与实际计费各多少、按哪个时段算的。价表里没有这个模型：两个数都
        不写，标明没有价，不估。"""
        if self.model not in self.prices["models"]:
            return {"unpriced": True}
        got, which, covered = actual_micro(self.prices, self.model, usage, when)
        out = {
            "usd_micro_peak": round(convert_micro(self.prices, self.model, usage), 4),
            "usd_micro": round(got, 4),
            "period": which,
        }
        return out if covered else {**out, "uncovered": True}


def tally(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """一份调用流水的花费：折算与实际各合计多少（毫美元，向上取整）、各时段几次、表没覆盖到的几次。

    有一行没有计价栏（旧流水、价表里没有这个模型，或端点没有给那一次调用的用量）就算不出来：两个数都写 None，
    不估。`no_usage` 是端点没有给用量的调用有几次。"""
    priced = [r for r in rows if "usd_micro" in r]
    whole = bool(rows) and len(priced) == len(rows)

    def milli(key: str) -> int | None:
        return math.ceil(sum(float(r[key]) for r in priced) / 1000 - 1e-9) if whole else None

    return {
        "calls": len(rows),
        "converted_usd_milli": milli("usd_micro_peak"),
        "actual_usd_milli": milli("usd_micro"),
        "by_period": {k: sum(1 for r in priced if r.get("period") == k) for k in (PEAK, OFF_PEAK, FLAT)},
        "uncovered": sum(1 for r in priced if r.get("uncovered")),
        "unpriced": len(rows) - len(priced),
        "no_usage": sum(1 for r in rows if r.get("no_usage")),
    }
