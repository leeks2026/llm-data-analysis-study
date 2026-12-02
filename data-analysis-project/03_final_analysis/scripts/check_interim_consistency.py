"""Reconcile final inputs with the 2nd-stage daily and time-period EDA."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
hourly = pd.read_csv(ROOT / "results/tables/hourly_subway.csv", dtype={"date": "string"})
assert not hourly.duplicated(["date", "direction", "time_band", "population"]).any()
common = hourly[(hourly.population == "common") &
                hourly.time_band.str.match(r"^(0[6-9]|1[0-9]|2[0-3])-[0-2][0-9]$")]
daily = common.groupby(["date", "direction"], observed=True).passengers.sum().unstack()
interim = pd.read_csv(ROOT / "results/interim/tables/daily_joined.csv", dtype={"date": "string"})
interim = interim[interim.population == "common"].set_index("date").sort_index()
assert daily.index.equals(interim.index)
assert daily["승차"].equals(interim.boardings_06_24.astype("int64"))
assert daily["하차"].equals(interim.alightings_06_24.astype("int64"))
board = common[common.direction == "승차"].copy()
board["hour"] = board.time_band.str[:2].astype(int)
board["period"] = board.hour.map({7: "morning", 8: "morning", 12: "midday", 13: "midday", 17: "evening", 18: "evening"})
period = board[board.period.notna()].groupby(["date", "period"], observed=True).passengers.sum().sort_index()
previous = pd.read_csv(ROOT / "results/interim/enriched_eda/daily_period_observations.csv", dtype={"date": "string"})
previous = previous.set_index(["date", "period"]).sort_index().boardings.astype("int64")
assert period.index.equals(previous.index) and period.equals(previous)
assert len(hourly) == 87680 and len(interim) == 1096 and len(period) == 3288
print("PASS: no duplicate aggregate keys; aggregate rows = 87,680")
print("PASS: both boarding and alighting totals agree for all 1,096 dates")
print("PASS: all 3,288 two-hour period values agree with the latest interim EDA")
print("PASS: unconfirmed dry candidates =", int(interim.dry_candidate_unconfirmed.sum()))
