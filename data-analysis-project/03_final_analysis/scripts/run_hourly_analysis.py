#!/usr/bin/env python3
"""Reproduce the final project's provisional hourly exposure analysis.

Data: KMA Seoul ASOS hourly archive, the audited stage-2 daily join, and the
existing common-station hourly subway aggregate. The analysis explicitly
retains ambiguities in precipitation blanks; it never asserts a causal effect.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.font_manager as fm
import numpy as np
import pandas as pd
import statsmodels.formula.api as smf
from statsmodels.stats.multitest import multipletests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "hourly_extension"
TABLES = OUT / "tables"
FIGURES = OUT / "figures"
HOURLY_SUBWAY = ROOT / "results" / "tables" / "hourly_subway.csv"
DAILY_JOIN = ROOT / "results" / "interim" / "tables" / "daily_joined.csv"
DAILY_WEATHER = ROOT / "data" / "raw" / "weather" / "asos_seoul_2023_2025.csv"
WEATHER_ARCHIVE = ROOT / "data" / "raw" / "weather" / "asos_seoul_hourly_2023_2025.zip"
HOLIDAYS = ROOT / "data" / "calendar" / "public_holidays_apr_oct_2023_2025.csv"

PERIODS = {7: "morning", 8: "morning", 12: "midday", 13: "midday", 17: "evening", 18: "evening"}
GROUPS = ("light", "3plus")
FONT = Path("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
if FONT.exists():
    fm.fontManager.addfont(str(FONT))
    plt.rcParams["font.family"] = fm.FontProperties(fname=str(FONT)).get_name()
plt.rcParams["axes.unicode_minus"] = False


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save(frame, name):
    frame.to_csv(TABLES / name, index=False, encoding="utf-8-sig")


def read_hourly_archive():
    raw = WEATHER_ARCHIVE.read_bytes()
    frames, source, found = [], [], set()
    with zipfile.ZipFile(io.BytesIO(raw)) as outer:
        for item in sorted(outer.infolist(), key=lambda x: x.filename):
            m = re.fullmatch(r"SURFACE_ASOS_108_HR_(202[345])_202[345]_202[456]\.zip", item.filename)
            require(m is not None, f"Unexpected archive member: {item.filename}")
            year = int(m.group(1))
            require(year not in found, f"Duplicate year: {year}")
            found.add(year)
            with zipfile.ZipFile(io.BytesIO(outer.read(item))) as inner:
                contents = inner.infolist()
                expected = item.filename[:-4] + ".csv"
                require(len(contents) == 1 and contents[0].filename == expected, "Unexpected nested CSV")
                csv_bytes = inner.read(contents[0])
                f = pd.read_csv(io.BytesIO(csv_bytes), encoding="cp949", low_memory=False)
                f["timestamp"] = pd.to_datetime(f["일시"], errors="raise")
                require(f["지점"].eq(108).all() and f.timestamp.dt.year.eq(year).all(), "Invalid station or year")
                source.append({"filename": expected, "rows": len(f), "sha256": hashlib.sha256(csv_bytes).hexdigest()})
                frames.append(f)
    require(found == {2023, 2024, 2025}, "Need 2023, 2024 and 2025")
    w = pd.concat(frames, ignore_index=True).sort_values("timestamp").reset_index(drop=True)
    expect = pd.date_range("2023-01-01 00:00", "2025-12-31 23:00", freq="h")
    require(not w.timestamp.duplicated().any() and pd.DatetimeIndex(w.timestamp).equals(expect),
            "Weather timestamps must cover every hour exactly once")
    w["rain_mm_hour"] = pd.to_numeric(w["강수량(mm)"], errors="raise")
    require(not w.rain_mm_hour.dropna().lt(0).any(), "Negative rainfall")
    return w, {"archive_sha256": hashlib.sha256(raw).hexdigest(), "source_files": source,
               "rows": len(w), "rain_blank": int(w.rain_mm_hour.isna().sum()),
               "rain_zero": int(w.rain_mm_hour.eq(0).sum()), "rain_positive": int(w.rain_mm_hour.gt(0).sum())}


def load_subway():
    h = pd.read_csv(HOURLY_SUBWAY, parse_dates=["date"])
    bands = [f"{hour:02d}-{hour+1:02d}" for hour in range(6, 24)]
    h = h.loc[h.population.eq("common") & h.time_band.isin(bands)].copy()
    require(not h.duplicated(["date", "time_band", "direction"]).any(), "Duplicate subway key")
    s = (h.pivot(index=["date", "time_band"], columns="direction", values="passengers")
         .rename(columns={"승차": "boardings", "하차": "alightings"}).reset_index())
    require(s[["boardings", "alightings"]].notna().all(axis=None), "Missing direction or count")
    require(len(s) == 1096 * 18 and s.date.nunique() == 1096, "Unexpected subway coverage")
    s["hour_start"] = s.time_band.str[:2].astype(int)
    d = pd.read_csv(DAILY_JOIN, parse_dates=["date"])
    d = d.loc[d.population.eq("common"), ["date", "boardings_06_24", "alightings_06_24", "temp_c",
                                           "dry_candidate_unconfirmed"]]
    require(not d.date.duplicated().any(), "Duplicated daily source dates")
    check = (s.groupby("date", as_index=False)[["boardings", "alightings"]].sum()
             .merge(d, on="date", how="outer", validate="one_to_one", indicator=True))
    require(check._merge.eq("both").all() and check.boardings.eq(check.boardings_06_24).all()
            and check.alightings.eq(check.alightings_06_24).all(), "Daily totals do not match stage 2")
    return s, d


def daily_alignment_diagnostic(w):
    daily = pd.read_csv(DAILY_WEATHER, encoding="cp949", parse_dates=["일시"])
    require(daily["지점"].eq(108).all() and not daily["일시"].duplicated().any(), "Daily weather key invalid")
    d = daily[["일시", "일강수량(mm)"]].rename(columns={"일시":"date", "일강수량(mm)":"daily_rain"})
    result = {}
    for name, offset in [("same_calendar_date", 0), ("observation_end_minus_one_hour", 1)]:
        day = (w.timestamp - pd.Timedelta(hours=offset)).dt.normalize()
        sums = w.groupby(day).rain_mm_hour.sum(min_count=1).rename("observed_nonblank_sum")
        x = d.merge(sums, left_on="date", right_index=True, how="left", validate="one_to_one")
        ok = x.daily_rain.gt(0) & x.observed_nonblank_sum.notna()
        delta = (x.loc[ok, "daily_rain"] - x.loc[ok, "observed_nonblank_sum"]).abs()
        result[name] = {"positive_days_compared": int(ok.sum()), "agree_within_0_05mm": int(delta.lt(.05).sum())}
    return result


def make_panel(s, d, w, holidays):
    s["weather_timestamp_assumed_end"] = s.date + pd.to_timedelta(s.hour_start + 1, unit="h")
    panel = s.merge(d[["date", "temp_c", "dry_candidate_unconfirmed"]], on="date", how="left",
                    validate="many_to_one", indicator="daily_match")
    panel = panel.merge(w[["timestamp", "rain_mm_hour"]], how="left", left_on="weather_timestamp_assumed_end",
                        right_on="timestamp", validate="one_to_one", indicator="hourly_match")
    require(len(panel) == len(s) and panel.daily_match.eq("both").all(), "Panel join invalid")
    require(panel.boardings.sum() == s.boardings.sum() and panel.alightings.sum() == s.alightings.sum(),
            "Join altered counts")
    panel["period"] = panel.hour_start.map(PERIODS)
    panel["weekday"] = panel.date.dt.day_of_week
    panel["year_month"] = panel.date.dt.strftime("%Y-%m")
    panel["public_holiday"] = panel.date.isin(holidays.date)
    panel["group"] = "unresolved"
    available = panel.hourly_match.eq("both") & panel.date.dt.month.between(4, 10)
    panel.loc[available & panel.rain_mm_hour.isna() & panel.dry_candidate_unconfirmed.eq(True), "group"] = "dry_candidate"
    panel.loc[available & panel.rain_mm_hour.eq(0), "group"] = "recorded_zero"
    panel.loc[available & panel.rain_mm_hour.ge(.1) & panel.rain_mm_hour.lt(3), "group"] = "light"
    panel.loc[available & panel.rain_mm_hour.ge(3), "group"] = "3plus"
    panel.loc[panel.hourly_match.ne("both"), "group"] = "missing_timestamp"
    panel.loc[~panel.date.dt.month.between(4, 10), "group"] = "winter_excluded"
    eligible = panel.period.notna() & panel.weekday.lt(5) & panel.date.dt.month.between(4, 10)
    selected = panel.loc[eligible & ~panel.public_holiday].copy()
    require(selected.hourly_match.eq("both").all(), "Selected exposure timestamp missing")
    return panel, selected, int(panel.loc[eligible & panel.public_holiday, "date"].nunique())


def fit(selected, baseline, name, cluster_unit="date"):
    df = selected.loc[selected.group.isin([baseline, *GROUPS])].copy()
    require(df.temp_c.notna().all() and df.boardings.gt(0).all(), "Missing temperature or invalid boardings")
    terms = []
    for period in ("morning", "midday", "evening"):
        for group in GROUPS:
            col = f"{period}_{group}"
            df[col] = (df.period.eq(period) & df.group.eq(group)).astype(int)
            require(df[col].sum() > 0, f"Missing observations: {col}")
            terms.append(col)
    formula = "np.log(boardings) ~ C(hour_start) + C(year_month) + C(weekday) + temp_c + " + " + ".join(terms)
    fit0 = smf.ols(formula, data=df).fit()
    require(np.linalg.matrix_rank(fit0.model.exog) == fit0.model.exog.shape[1], "Model design is rank deficient")
    require(cluster_unit in {"date", "week"}, "Invalid cluster unit")
    clusters = df.date if cluster_unit == "date" else df.date.dt.to_period("W-SUN").astype(str)
    result = fit0.get_robustcov_results(cov_type="cluster", groups=clusters, use_correction=True, use_t=True)
    names = fit0.model.exog_names
    conf = result.conf_int(alpha=.05)
    rows = []
    for period in ("morning", "midday", "evening"):
        for group in GROUPS:
            n = names.index(f"{period}_{group}")
            part = df.loc[df.period.eq(period) & df.group.eq(group)]
            rows.append({"model": name, "reference": baseline, "period": period, "rain_group": group,
                         "date_hour_rows": len(part), "unique_dates": part.date.nunique(),
                         "beta": result.params[n], "adjusted_pct": (np.exp(result.params[n])-1)*100,
                         "ci_low_pct": (np.exp(conf[n, 0])-1)*100, "ci_high_pct": (np.exp(conf[n, 1])-1)*100,
                         "p_value": result.pvalues[n]})
    contrasts = []
    for group in GROUPS:
        for p1,p2 in [("morning","midday"),("morning","evening"),("midday","evening")]:
            vec = np.zeros(len(names))
            vec[names.index(f"{p1}_{group}")] = 1
            vec[names.index(f"{p2}_{group}")] = -1
            test = result.t_test(vec)
            interval = test.conf_int()[0]
            contrasts.append({"model":name, "rain_group":group, "contrast":f"{p1} - {p2}",
                              "log_difference":float(np.asarray(test.effect).squeeze()),
                              "ratio_percent_difference":float((np.exp(np.asarray(test.effect).squeeze())-1)*100),
                              "ci_low_pct":float((np.exp(interval[0])-1)*100),
                              "ci_high_pct":float((np.exp(interval[1])-1)*100),
                              "p_value":float(np.asarray(test.pvalue).squeeze())})
    # Six exploratory contrasts (three pairs for each of two rain bands) form
    # one family per model. Confidence intervals remain pointwise, not adjusted.
    adjusted = multipletests([item["p_value"] for item in contrasts], method="holm")[1]
    for item, p_holm in zip(contrasts, adjusted):
        item["p_holm_within_model"] = float(p_holm)
    residuals = pd.DataFrame({"date": df.date.to_numpy(), "residual": np.asarray(fit0.resid)})
    daily_residuals = residuals.groupby("date", as_index=False).residual.mean()
    prior = daily_residuals.rename(columns={"residual": "previous_residual"}).copy()
    prior["date"] += pd.Timedelta(days=1)
    pairs = daily_residuals.merge(prior, on="date", how="inner", validate="one_to_one")
    residual_corr = float(pairs.residual.corr(pairs.previous_residual)) if len(pairs) >= 3 else None
    return rows, contrasts, {"model": name, "reference": baseline, "formula":formula, "rows":len(df),
                             "unique_dates":int(df.date.nunique()), "parameters":len(names),
                             "covariance":f"{cluster_unit}-clustered, finite-sample corrected; Student t intervals",
                             "cluster_count":int(pd.Series(clusters).nunique()),
                             "consecutive_calendar_day_residual_pairs":len(pairs),
                             "consecutive_calendar_day_mean_residual_correlation":residual_corr,
                             "public_holidays_excluded":True}


def make_figure(model):
    fig, ax = plt.subplots(figsize=(8.4, 4.2))
    x = np.arange(3)
    for offset, group, marker, text in [(-.12, "light", "o", "시간당 0.1~3mm 미만"),
                                         (.12, "3plus", "s", "시간당 3mm 이상")]:
        part = model.loc[model.rain_group.eq(group)].set_index("period").loc[["morning","midday","evening"]]
        y = part.adjusted_pct.to_numpy()
        ax.errorbar(x+offset, y, yerr=np.vstack([y-part.ci_low_pct.to_numpy(), part.ci_high_pct.to_numpy()-y]),
                    fmt=marker, color="black", capsize=3, linestyle="none", label=text)
    ax.axhline(0, color="0.45", linewidth=.9, linestyle="--")
    ax.set_xticks(x, ["출근 07-09시", "낮 12-14시", "퇴근 17-19시"])
    ax.set_ylabel("미확인 후보 대비 보정 차이 (%)")
    ax.legend(frameon=False, ncol=2, fontsize=9)
    ax.grid(axis="y", color=".88")
    ax.spines[["top","right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(FIGURES / "adjusted_hourly_comparison.png", dpi=180, bbox_inches="tight")
    plt.close(fig)


def make_context_figures(summary, estimates, contrasts):
    order = ["morning", "midday", "evening"]
    labels = ["출근 07-09시", "낮 12-14시", "퇴근 17-19시"]
    x = np.arange(3)
    fig, ax = plt.subplots(figsize=(8.4, 4.2))
    for offset, group, tone, label in [(-.24, "dry_candidate", "0.82", "미확인 후보"),
                                       (0, "light", "0.52", "0.1~3mm 미만/시간"),
                                       (.24, "3plus", "0.22", "3mm 이상/시간")]:
        part = summary.loc[summary.group.eq(group)].set_index("period").loc[order]
        bars = ax.bar(x + offset, part.mean_boardings / 10000, width=.23, color=tone,
                      edgecolor="black", label=label)
        for bar, n in zip(bars, part.unique_dates):
            ax.annotate(f"{int(n)}일", (bar.get_x() + bar.get_width()/2, bar.get_height()),
                        ha="center", va="bottom", fontsize=8, xytext=(0, 3), textcoords="offset points")
    ax.set_xticks(x, labels)
    ax.set_ylabel("시간당 평균 승차 건수 (만 건)")
    ax.set_ylim(0, ax.get_ylim()[1] * 1.1)
    ax.legend(frameon=False, ncol=3, fontsize=8)
    ax.grid(axis="y", color=".88")
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(FIGURES / "hourly_descriptive_comparison.png", dpi=180, bbox_inches="tight")
    plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(9.5, 4.4), sharex=True)
    pairs = ["morning - midday", "morning - evening", "midday - evening"]
    pair_labels = ["출근 - 낮", "출근 - 퇴근", "낮 - 퇴근"]
    for ax, (group, title) in zip(axes, [("light", "0.1~3mm 미만/시간"), ("3plus", "3mm 이상/시간")]):
        part = contrasts[(contrasts.model == "main") & (contrasts.rain_group == group)].set_index("contrast").loc[pairs]
        val = part.ratio_percent_difference.to_numpy()
        ax.errorbar(val, np.arange(3), xerr=np.vstack([val-part.ci_low_pct.to_numpy(), part.ci_high_pct.to_numpy()-val]),
                    fmt="o", color="black", capsize=3, linestyle="none")
        ax.axvline(0, color="0.45", linewidth=.9, linestyle="--")
        ax.set_yticks(np.arange(3), pair_labels)
        ax.invert_yaxis()
        ax.set_title(title)
        ax.grid(axis="x", color=".88")
        ax.spines[["top", "right"]].set_visible(False)
    fig.supxlabel("시간대별 보정 비율의 직접 비교 (%)")
    fig.tight_layout()
    fig.savefig(FIGURES / "period_direct_contrasts.png", dpi=180, bbox_inches="tight")
    plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(9.5, 4.2), sharey=True)
    for ax, (group, title) in zip(axes, [("light", "0.1~3mm 미만/시간"), ("3plus", "3mm 이상/시간")]):
        for offset, model, marker, label in [(-.12, "main", "o", "미확인 후보 기준"),
                                              (.12, "sensitivity_recorded_zero", "s", "0.0mm 기록 기준")]:
            part = estimates[(estimates.model == model) & (estimates.rain_group == group)].set_index("period").loc[order]
            val = part.adjusted_pct.to_numpy()
            ax.errorbar(x+offset, val, yerr=np.vstack([val-part.ci_low_pct.to_numpy(), part.ci_high_pct.to_numpy()-val]),
                        fmt=marker, color="black", capsize=3, linestyle="none", label=label)
        ax.axhline(0, color="0.45", linewidth=.9, linestyle="--")
        ax.set_xticks(x, labels, rotation=20, ha="right", fontsize=8)
        ax.set_title(title)
        ax.grid(axis="y", color=".88")
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].set_ylabel("기준 집단 대비 보정 차이 (%)")
    axes[0].legend(frameon=False, fontsize=8)
    fig.tight_layout()
    fig.savefig(FIGURES / "baseline_sensitivity.png", dpi=180, bbox_inches="tight")
    plt.close(fig)


def matched_comparison(selected):
    """Compare rain hours with at least two candidate dry days in exact calendar/hour strata."""
    keys = ["year_month", "weekday", "hour_start"]
    ref = (selected[selected.group.eq("dry_candidate")].groupby(keys, observed=True)
           .boardings.agg(reference_mean="mean", reference_days="size").reset_index())
    rainy = selected[selected.group.isin(GROUPS)].merge(ref, on=keys, how="left", validate="many_to_one")
    rainy["matched"] = rainy.reference_days.ge(2) & rainy.reference_mean.gt(0)
    rainy["relative_difference_pct"] = np.where(rainy.matched,
            (rainy.boardings / rainy.reference_mean - 1) * 100, np.nan)
    matched = rainy[rainy.matched].copy()
    table = (matched.groupby(["period", "group"], observed=True)
             .agg(matched_date_hour_rows=("date", "size"), matched_unique_dates=("date", "nunique"),
                  mean_relative_difference_pct=("relative_difference_pct", "mean"),
                  median_relative_difference_pct=("relative_difference_pct", "median"))
             .reset_index())
    all_counts = (rainy.groupby(["period", "group"], observed=True)
                  .agg(rain_date_hour_rows=("date", "size"), rain_unique_dates=("date", "nunique"))
                  .reset_index())
    return all_counts.merge(table, on=["period", "group"], how="left", validate="one_to_one")


def main():
    TABLES.mkdir(parents=True, exist_ok=True)
    FIGURES.mkdir(parents=True, exist_ok=True)
    weather, source = read_hourly_archive()
    subway, daily = load_subway()
    holidays = pd.read_csv(HOLIDAYS, parse_dates=["date"])
    require(not holidays.date.duplicated().any() and len(holidays) == 30, "Unexpected holiday calendar")
    require(holidays.date.dt.year.between(2023, 2025).all() and holidays.date.dt.month.between(4, 10).all()
            and holidays.date.dt.day_of_week.lt(5).all(), "Holiday calendar is outside scope")
    alignment = daily_alignment_diagnostic(weather)
    panel, selected, holiday_dates = make_panel(subway, daily, weather, holidays)
    summary = (selected.groupby(["period", "group"], observed=True)
               .agg(date_hour_rows=("date","size"), unique_dates=("date","nunique"),
                    mean_boardings=("boardings","mean"), median_boardings=("boardings","median"))
               .reset_index())
    save(summary, "descriptive_by_period.csv")
    save(panel, "joined_hourly_panel.csv")
    matched = matched_comparison(selected)
    save(matched, "matched_calendar_hour_comparison.csv")
    all_rows, all_contrasts, model_info = [], [], []
    no_labor_day = selected.loc[~((selected.date.dt.month == 5) & (selected.date.dt.day == 1))]
    for data, reference, label, cluster_unit in [
        (selected, "dry_candidate", "main", "date"),
        (selected, "recorded_zero", "sensitivity_recorded_zero", "date"),
        (no_labor_day, "dry_candidate", "sensitivity_exclude_labor_day", "date"),
        (selected, "dry_candidate", "sensitivity_week_clusters", "week"),
    ]:
        rows, contrasts, info = fit(data, reference, label, cluster_unit)
        all_rows += rows
        all_contrasts += contrasts
        model_info.append(info)
    estimates = pd.DataFrame(all_rows)
    save(estimates, "model_estimates.csv")
    contrast_table = pd.DataFrame(all_contrasts)
    save(contrast_table, "period_contrasts.csv")
    make_figure(estimates[estimates.model.eq("main")])
    make_context_figures(summary, estimates, contrast_table)
    kst = dt.timezone(dt.timedelta(hours=9))
    audit = {"run_time_kst":dt.datetime.now(kst).isoformat(timespec="seconds"), "weather":source,
             "daily_alignment_diagnostic":alignment, "panel_rows":len(panel),
             "panel_unique_date_hours":not panel.duplicated(["date","hour_start"]).any(),
             "daily_boarding_and_alighting_match_stage_2":True,
             "selected_warm_season_weekday_nonholiday_rows":len(selected),
             "public_holiday_dates_excluded":holiday_dates, "holiday_calendar_sha256":hashlib.sha256(HOLIDAYS.read_bytes()).hexdigest(),
             "models":model_info,
             "limitations":["The observation-ending time convention is supported by a daily reconciliation, not independently confirmed for every ASOS value.",
                            "Rain blanks are unresolved; a tentative dry-day group is not a verified zero-rain group.",
                            "Winter precipitation observations are 3-hourly and excluded from 1-hour comparison.",
                            "Stage 3 excludes sourced public holidays; stage 2's descriptive weekdays include them.",
                            "Station 108 cannot represent every subway station.",
                            "Date clusters do not account for between-day serial correlation; estimates are associations."]}
    (OUT / "analysis_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=== Final hourly rainfall-subway analysis ===")
    print("Run time (KST):", audit["run_time_kst"])
    print("Weather hourly rows:", source["rows"], "blank/0.0/positive:",
          source["rain_blank"], source["rain_zero"], source["rain_positive"])
    print("Daily rainfall reconciliation:", alignment)
    print("Subway date/hour rows:", len(panel), "; daily totals match stage 2:", True)
    print("Warm-season nonholiday weekday rows:", len(selected), "; public-holiday dates excluded:", holiday_dates)
    print("\n=== Descriptive: date-hours and distinct dates ===")
    print(summary.to_string(index=False, float_format=lambda v:f"{v:,.1f}"))
    print("\n=== Main adjusted associations: exploratory ===")
    print(estimates.loc[estimates.model.eq("main"),
          ["period","rain_group","unique_dates","adjusted_pct","ci_low_pct","ci_high_pct"]]
          .to_string(index=False, float_format=lambda v:f"{v:,.2f}"))
    print("\n=== Exact-calendar/hour matched comparison (minimum 2 reference days) ===")
    print(matched.to_string(index=False, float_format=lambda v:f"{v:,.2f}"))
    print("\n=== Direct period contrasts (pointwise 95% intervals, Holm-adjusted p values) ===")
    print(pd.DataFrame(all_contrasts).query("model == 'main'")
          [["rain_group", "contrast", "ratio_percent_difference", "ci_low_pct", "ci_high_pct", "p_holm_within_model"]]
          .to_string(index=False, float_format=lambda v:f"{v:,.2f}"))
    print("\n=== Cluster sensitivity and consecutive-date residual diagnostic ===")
    print(estimates.loc[estimates.model.eq("sensitivity_week_clusters"),
          ["period", "rain_group", "adjusted_pct", "ci_low_pct", "ci_high_pct"]]
          .to_string(index=False, float_format=lambda v:f"{v:,.2f}"))
    print("Main model consecutive calendar-day residual pairs / correlation:",
          model_info[0]["consecutive_calendar_day_residual_pairs"], "/",
          round(model_info[0]["consecutive_calendar_day_mean_residual_correlation"], 4))
    print("\nOutputs:", OUT)


if __name__ == "__main__":
    main()
