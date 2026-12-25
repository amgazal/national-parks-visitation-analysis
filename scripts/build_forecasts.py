"""Backtest the forecasts, run the recovery comparison and write their reports and figures."""
from pathlib import Path
import json
import sys
import warnings

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.analysis import load_park_metadata, load_recreation_visits  # noqa: E402
from src import forecast as fc, recovery as rc  # noqa: E402

ORDINARY, PANDEMIC, RECENT = list(range(2008, 2020)), [2020, 2021, 2022], [2023, 2024, 2025]
BEST, NAIVE = "boosting", "same_month_last_year"
INK, BLUE, ORANGE, GRAY = "#1b2530", "#1f5fa8", "#c2571a", "#8a96a3"
TYPE_NAMES = {1: "Short summer season", 2: "Broad summer season", 3: "Spring peak, open all year"}
NAMES = {"same_month_last_year": "Same month last year", "three_year_average": "Three-year average", "ridge": "Ridge regression", "boosting": "Gradient boosting"}


def style(ax, title, xlabel="", ylabel=""):
    ax.set_title(title, loc="left", fontsize=13, fontweight="bold", color=INK, pad=12)
    ax.set_xlabel(xlabel, color=INK); ax.set_ylabel(ylabel, color=INK)
    ax.spines[["top", "right"]].set_visible(False); ax.grid(axis="y", color="#e3e7eb"); ax.set_axisbelow(True)


def save(fig, name):
    fig.tight_layout(); fig.savefig(ROOT / "figures" / f"{name}.png", dpi=160); plt.close(fig)


def main() -> None:
    warnings.filterwarnings("ignore", message="Quarantining")
    reports = ROOT / "reports"
    visits = load_recreation_visits(ROOT / "data/raw/Main_Data.csv")
    names = load_park_metadata(ROOT / "data/raw/nps_parks_api.json").set_index("UnitCode").FullName

    # ---- Forecasts ------------------------------------------------------
    rows = fc.make_rows(visits)
    ordinary, pandemic, recent = (fc.backtest(rows, years) for years in (ORDINARY, PANDEMIC, RECENT))
    errors = fc.unit_errors(pd.concat([ordinary, pandemic, recent]))
    by_year = errors.groupby("target_year")[fc.METHODS].median()
    by_year.assign(units=errors.groupby("target_year").size()).round(4).to_csv(reports / "forecast_errors_by_year.csv")
    tests = pd.DataFrame([{"period": label, **fc.compare(errors[errors.target_year.isin(years)], method, NAIVE)}
                          for label, years in (("2008-2019", ORDINARY), ("2023-2025", RECENT)) for method in fc.METHODS[1:]])
    tests.round(4).to_csv(reports / "forecast_comparison.csv", index=False)

    calm = pd.concat([ordinary, recent])
    ranges = fc.add_ranges(calm, BEST)
    coverage = ranges.groupby("target_year").agg(coverage=("covered", "mean"), median_width=("relative_width", "median"), months=("covered", "size"))
    coverage.round(4).to_csv(reports / "range_coverage.csv")
    ranges["steadiness"] = pd.qcut(ranges.volatility, 3, labels=["steady", "middle", "erratic"])
    by_unit = ranges.groupby("steadiness", observed=True).agg(coverage=("covered", "mean"), median_width=("relative_width", "median"))
    by_unit.round(4).to_csv(reports / "range_coverage_by_steadiness.csv")
    ahead = fc.next_year(rows, calm, BEST)
    ahead.insert(1, "name", ahead.unit.map(names).fillna(ahead.unit))
    ahead.round({"forecast": 0, "low": 0, "high": 0}).to_csv(reports / "forecast_2026.csv", index=False)

    # ---- Recovery -------------------------------------------------------
    annual = rc.yearly_table(visits)
    gap = rc.gaps(annual, 2019, 6)
    recovery, placebo = rc.summarize(gap), rc.placebos(annual, 6)
    recovery.assign(year=recovery.years_after + 2019).round(4).to_csv(reports / "recovery.csv", index=False)
    placebo.round(4).to_csv(reports / "recovery_placebos.csv", index=False)
    band = placebo.groupby("years_after").median_gap.agg(["min", "max"])

    # ---- Seasonal types -------------------------------------------------
    shares = rc.seasonal_shares(visits, 2023, 2025)
    choice = rc.choose_types(shares)
    choice.round(3).to_csv(reports / "seasonal_type_choice.csv", index=False)
    # The most detailed split that still puts units in the same groups on refitting.
    k = int(choice.loc[choice.worst.ge(.85), "types"].max())
    types = rc.assign_types(shares, k)
    profile = shares.groupby(types).mean()
    profile.assign(units=types.value_counts()).round(4).to_csv(reports / "seasonal_types.csv")
    types.to_frame().assign(name=types.index.map(names)).to_csv(reports / "seasonal_type_by_unit.csv")
    earlier = rc.assign_types(rc.seasonal_shares(visits, 2017, 2019), k)
    both = types.index.intersection(earlier.index)

    summary = {
        "forecast_units": int(rows.loc[rows.target_year.eq(2025), "unit"].nunique()),
        "unit_years_tested": {"2008-2019": int(errors.target_year.isin(ORDINARY).sum()), "2023-2025": int(errors.target_year.isin(RECENT).sum())},
        "comparison": tests.round(4).to_dict("records"),
        "error_2020": by_year.loc[2020].round(3).to_dict(),
        "range_coverage": {"target": .8, "ordinary": round(ranges[ranges.target_year <= 2019].covered.mean(), 3), "recent": round(ranges[ranges.target_year >= 2023].covered.mean(), 3)},
        "recovery": [{"year": int(r.years_after + 2019), "median_gap": round(r.median_gap, 3), "low": round(r.low, 3), "high": round(r.high, 3), "share_below": round(r.share_below, 3),
                      "placebo_min": round(band.loc[r.years_after, "min"], 3), "placebo_max": round(band.loc[r.years_after, "max"], 3)} for r in recovery.itertuples()],
        "recovery_units": int(len(gap)), "placebo_periods": int(placebo.base_end.nunique()),
        "seasonal_types": {"count": k, "units": types.value_counts().sort_index().tolist(), "same_type_as_2017_2019": round(float((types[both] == earlier[both]).mean()), 3)},
    }
    (reports / "forecast_summary.json").write_text(json.dumps(summary, indent=2) + "\n")

    # ---- Figures --------------------------------------------------------
    fig, ax = plt.subplots(figsize=(10, 5.2))
    shown = by_year.drop(index=PANDEMIC)
    for method, color, width in ((NAIVE, GRAY, 2), (BEST, BLUE, 2.6)):
        for part in (shown.loc[:2019, method], shown.loc[2023:, method]):
            ax.plot(part.index, part * 100, marker="o", color=color, lw=width, label=NAMES[method] if part.index[0] == 2008 else None)
    ax.axvspan(2019.5, 2022.5, color="#f0f2f4"); ax.text(2021, 10.6, "Pandemic years\nleft out", ha="center", fontsize=9, color="#55606b")
    ax.set_xticks([2008, 2011, 2014, 2017, 2020, 2023, 2025]); ax.set_ylim(10, 23); ax.legend(frameon=False, loc="upper left")
    style(ax, "The model beats last year's numbers in ordinary years, not clearly since 2023", ylabel="Median miss, % of a unit's annual visits")
    save(fig, "forecast_backtest")

    fig, ax = plt.subplots(figsize=(10, 5.2))
    for _, run in placebo.groupby("base_end"):
        ax.plot(run.years_after, run.median_gap * 100, color="#c9d0d7", lw=1, zorder=1)
    ax.plot([], [], color="#c9d0d7", label=f"{placebo.base_end.nunique()} earlier periods, same calculation")
    ax.fill_between(recovery.years_after, recovery.low * 100, recovery.high * 100, color=ORANGE, alpha=.18, lw=0)
    ax.plot(recovery.years_after, recovery.median_gap * 100, color=ORANGE, marker="o", lw=2.6, label="After 2019, with 95% interval")
    ax.axhline(0, color=INK, lw=1); ax.set_xticks(range(1, 7), [f"{i}\n({2019 + i})" for i in range(1, 7)]); ax.legend(frameon=False, loc="lower right")
    style(ax, "By 2023 the gap looked like ordinary drift. In 2025 it did not", "Years after the base period", "Median unit's change from its three-year base, %")
    save(fig, "recovery_vs_placebo")

    fig, ax = plt.subplots(figsize=(10, 5.2))
    for i, color in zip(profile.index, (ORANGE, BLUE, "#3b7d4f", GRAY, INK)):
        ax.plot(range(1, 13), profile.loc[i] * 100, marker="o", color=color, lw=2.4, label=f"{TYPE_NAMES.get(i, f'Type {i}')} ({int((types == i).sum())} units)")
    ax.set_xticks(range(1, 13), "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()); ax.legend(frameon=False)
    style(ax, f"Units fall into {k} repeatable seasonal types, 2023–2025", ylabel="Average share of the year's visits, %")
    save(fig, "seasonal_types")

    fig, axes = plt.subplots(1, 3, figsize=(13, 4.4))
    for ax, unit in zip(axes, ("GRSM", "ACAD", "EVER")):
        past = visits[visits.UnitCode.eq(unit) & visits.Year.between(2023, 2025)].sort_values(["Year", "Month"])
        future = ahead[ahead.unit.eq(unit)]
        ax.plot(range(len(past)), past.Value / 1e6, color=INK, lw=1.6)
        x = range(len(past), len(past) + 12)
        ax.fill_between(x, future.low / 1e6, future.high / 1e6, color=BLUE, alpha=.2, lw=0); ax.plot(x, future.forecast / 1e6, color=BLUE, lw=2)
        ax.set_xticks([0, 12, 24, 36], ["2023", "2024", "2025", "2026"]); ax.set_ylim(0)
        style(ax, names.get(unit, unit).replace(" National Park", ""), ylabel="Visits, millions" if unit == "GRSM" else "")
    fig.suptitle("2026 forecasts with 80% ranges", x=.01, ha="left", fontsize=13, color=INK)
    save(fig, "forecast_2026")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
