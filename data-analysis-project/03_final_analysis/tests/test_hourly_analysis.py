"""Independent checks of key joins, classification and reported model values."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import t

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "hourly_extension"
TABLES = OUT / "tables"


class HourlyAnalysisIntegrity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.panel = pd.read_csv(TABLES / "joined_hourly_panel.csv", parse_dates=["date", "timestamp",
                                                                                "weather_timestamp_assumed_end"])
        cls.summary = pd.read_csv(TABLES / "descriptive_by_period.csv")
        cls.estimates = pd.read_csv(TABLES / "model_estimates.csv")
        cls.contrasts = pd.read_csv(TABLES / "period_contrasts.csv")
        cls.matched = pd.read_csv(TABLES / "matched_calendar_hour_comparison.csv")
        cls.audit = json.loads((OUT / "analysis_audit.json").read_text(encoding="utf-8"))
        cls.holidays = pd.read_csv(ROOT / "data" / "calendar" / "public_holidays_apr_oct_2023_2025.csv",
                                   parse_dates=["date"])

    def test_one_to_one_keys_and_timing(self):
        p = self.panel
        self.assertEqual(len(p), 1096 * 18)
        self.assertFalse(p.duplicated(["date", "hour_start"]).any())
        expected = p.date + pd.to_timedelta(p.hour_start + 1, unit="h")
        self.assertTrue(p.weather_timestamp_assumed_end.eq(expected).all())
        self.assertEqual(self.audit["daily_alignment_diagnostic"]["observation_end_minus_one_hour"]
                         ["agree_within_0_05mm"], 336)
        self.assertTrue(self.audit["daily_boarding_and_alighting_match_stage_2"])

    def test_precipitation_classes_preserve_blanks(self):
        p = self.panel
        dry = p[p.group.eq("dry_candidate")]
        self.assertTrue(dry.rain_mm_hour.isna().all())
        self.assertTrue(dry.dry_candidate_unconfirmed.eq(True).all())
        self.assertTrue(p.loc[p.group.eq("recorded_zero"), "rain_mm_hour"].eq(0).all())
        light = p.loc[p.group.eq("light"), "rain_mm_hour"]
        self.assertTrue((light.ge(.1) & light.lt(3)).all())
        self.assertTrue(p.loc[p.group.eq("3plus"), "rain_mm_hour"].ge(3).all())
        winter = ~p.date.dt.month.between(4, 10)
        self.assertTrue(p.loc[winter, "group"].eq("winter_excluded").all())

    def test_holidays_and_descriptive_values(self):
        p = self.panel
        self.assertEqual(len(self.holidays), 30)
        self.assertFalse(self.holidays.date.duplicated().any())
        p = p[p.period.notna() & p.weekday.lt(5) & p.date.dt.month.between(4, 10)
              & ~p.date.isin(self.holidays.date)]
        self.assertEqual(len(p), self.audit["selected_warm_season_weekday_nonholiday_rows"])
        for row in self.summary.itertuples():
            x = p[p.period.eq(row.period) & p.group.eq(row.group)]
            self.assertEqual(len(x), row.date_hour_rows)
            self.assertEqual(x.date.nunique(), row.unique_dates)
            self.assertAlmostEqual(x.boardings.mean(), row.mean_boardings, places=6)
            self.assertAlmostEqual(x.boardings.median(), row.median_boardings, places=6)

    def test_model_against_independent_cluster_calculation(self):
        p = self.panel
        d = p[p.period.notna() & p.weekday.lt(5) & p.date.dt.month.between(4, 10)
              & ~p.date.isin(self.holidays.date) & p.group.isin(["dry_candidate", "light", "3plus"])].copy()
        d = d.reset_index(drop=True)
        blocks = [pd.DataFrame({"intercept": np.ones(len(d))})]
        for col in ["hour_start", "year_month", "weekday"]:
            blocks.append(pd.get_dummies(d[col].astype("category"), prefix=col, drop_first=True, dtype=float))
        blocks.append(d[["temp_c"]].astype(float))
        names = []
        for period in ["morning", "midday", "evening"]:
            for group in ["light", "3plus"]:
                name = period + "_" + group
                names.append(name)
                blocks.append(pd.DataFrame({name: (d.period.eq(period) & d.group.eq(group)).astype(float)}))
        design = pd.concat(blocks, axis=1)
        x, y = design.to_numpy(dtype=float), np.log(d.boardings.to_numpy(dtype=float))
        beta, _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
        self.assertEqual(rank, x.shape[1])
        residual = y - x @ beta
        bread = np.linalg.inv(x.T @ x)
        scores = x * residual[:, None]
        grouped = pd.DataFrame(scores).groupby(d.date).sum().to_numpy()
        n, k, clusters = len(d), x.shape[1], len(grouped)
        covariance = bread @ (grouped.T @ grouped) @ bread
        covariance *= (clusters / (clusters - 1)) * ((n - 1) / (n - k))
        critical = t.ppf(.975, clusters - 1)
        estimates = self.estimates[self.estimates.model.eq("main")]
        for row in estimates.itertuples():
            i = design.columns.get_loc(row.period + "_" + row.rain_group)
            se = np.sqrt(covariance[i, i])
            self.assertAlmostEqual(beta[i], row.beta, places=9)
            self.assertAlmostEqual((np.exp(beta[i] - critical * se) - 1) * 100, row.ci_low_pct, places=7)
            self.assertAlmostEqual((np.exp(beta[i] + critical * se) - 1) * 100, row.ci_high_pct, places=7)

        # Recompute each planned time-period contrast directly from the independent
        # coefficient vector and cluster covariance, not from the output p values.
        contrasts = self.contrasts[self.contrasts.model.eq("main")].copy()
        self.assertEqual(len(contrasts), 6)
        independently_computed = []
        for row in contrasts.itertuples():
            left, right = row.contrast.split(" - ")
            i = design.columns.get_loc(left + "_" + row.rain_group)
            j = design.columns.get_loc(right + "_" + row.rain_group)
            difference = beta[i] - beta[j]
            se = np.sqrt(covariance[i, i] + covariance[j, j] - 2 * covariance[i, j])
            p = float(2 * t.sf(abs(difference / se), clusters - 1))
            independently_computed.append(p)
            self.assertAlmostEqual(difference, row.log_difference, places=9)
            self.assertAlmostEqual((np.exp(difference - critical * se) - 1) * 100, row.ci_low_pct, places=7)
            self.assertAlmostEqual((np.exp(difference + critical * se) - 1) * 100, row.ci_high_pct, places=7)
            self.assertAlmostEqual(p, row.p_value, places=8)
        pvalues = np.asarray(independently_computed)
        order = np.argsort(pvalues)
        sorted_adjusted = np.minimum(1, np.maximum.accumulate(
            [pvalues[index] * (len(pvalues) - rank) for rank, index in enumerate(order)]))
        adjusted = np.empty_like(pvalues)
        adjusted[order] = sorted_adjusted
        np.testing.assert_allclose(adjusted, contrasts.p_holm_within_model, atol=1e-8)

        # Weekly grouping is an additional sensitivity check for dependence
        # across days, not a claim that all serial dependence is removed.
        week = d.date.dt.to_period("W-SUN").astype(str)
        weekly_scores = pd.DataFrame(scores).groupby(week).sum().to_numpy()
        week_clusters = len(weekly_scores)
        weekly_cov = bread @ (weekly_scores.T @ weekly_scores) @ bread
        weekly_cov *= (week_clusters / (week_clusters - 1)) * ((n - 1) / (n - k))
        weekly_critical = t.ppf(.975, week_clusters - 1)
        weekly = self.estimates[self.estimates.model.eq("sensitivity_week_clusters")]
        self.assertEqual(len(weekly), 6)
        for row in weekly.itertuples():
            i = design.columns.get_loc(row.period + "_" + row.rain_group)
            se = np.sqrt(weekly_cov[i, i])
            self.assertAlmostEqual(beta[i], row.beta, places=9)
            self.assertAlmostEqual((np.exp(beta[i] - weekly_critical * se) - 1) * 100, row.ci_low_pct, places=7)
            self.assertAlmostEqual((np.exp(beta[i] + weekly_critical * se) - 1) * 100, row.ci_high_pct, places=7)

    def test_exact_calendar_hour_matching(self):
        p = self.panel
        d = p[p.period.notna() & p.weekday.lt(5) & p.date.dt.month.between(4, 10)
              & ~p.date.isin(self.holidays.date)].copy()
        keys = ["year_month", "weekday", "hour_start"]
        ref = d[d.group.eq("dry_candidate")].groupby(keys).boardings.agg(["size", "mean"])
        rainy = d[d.group.isin(["light", "3plus"])].join(ref, on=keys)
        rainy = rainy[rainy["size"].ge(2)].copy()
        rainy["pct"] = (rainy.boardings / rainy["mean"] - 1) * 100
        for row in self.matched.itertuples():
            part = rainy[rainy.period.eq(row.period) & rainy.group.eq(row.group)]
            self.assertEqual(len(part), row.matched_date_hour_rows)
            self.assertEqual(part.date.nunique(), row.matched_unique_dates)
            self.assertAlmostEqual(part.pct.mean(), row.mean_relative_difference_pct, places=8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
