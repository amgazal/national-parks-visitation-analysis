"""Forecast next year's monthly visits, unit by unit, and say how wrong to expect to be.

The question is the one a park planner faces each December: given everything
reported so far, how many recreation visits will each month of next year bring?

Every choice below is made with information available at that December. Units
qualify on their own past, features stop at the origin, models are refitted for
each test year on earlier target years only, and prediction ranges are sized
from forecast errors that had already been observed.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.compose import ColumnTransformer

DISRUPTED = (2020, 2021, 2022)  # Target or reference year falls in the pandemic.
HISTORY = 5                     # Complete years a unit needs before the origin.
MIN_ANNUAL = 10_000             # Smaller units swing on counting noise.
FIRST_TARGET = 1990
NUMERIC = ["level3", "level5", "growth1", "growth3", "autumn", "share", "volatility", "size"]
METHODS = ["same_month_last_year", "three_year_average", "ridge", "boosting"]


def to_cube(visits: pd.DataFrame) -> tuple[np.ndarray, list[int], list[str]]:
    """Visits as [unit, year, month], with NaN where a month was not reported."""
    years = list(range(int(visits.Year.min()), int(visits.Year.max()) + 1))
    units = sorted(visits.UnitCode.unique())
    cube = np.full((len(units), len(years), 12), np.nan)
    row = {code: i for i, code in enumerate(units)}
    cube[visits.UnitCode.map(row).to_numpy(int), visits.Year.to_numpy() - years[0], visits.Month.to_numpy() - 1] = visits.Value.to_numpy()
    return cube, years, units


def make_rows(visits: pd.DataFrame, first_target: int = FIRST_TARGET, last_target: int | None = None) -> pd.DataFrame:
    """One row per unit, target year and month. Features use only years before the target."""
    cube, years, units = to_cube(visits)
    logs = np.log1p(cube)
    last_target = last_target or years[-1] + 1
    rows = []
    for target in range(first_target, last_target + 1):
        t = target - years[0]
        past, log_past = cube[:, t - HISTORY:t], logs[:, t - HISTORY:t]
        annual = past.sum(axis=2)
        keep = np.isfinite(past).all(axis=(1, 2)) & (annual.mean(axis=1) >= MIN_ANNUAL) & (annual > 0).all(axis=1)
        if not keep.any():
            continue
        past, log_past, annual = past[keep], log_past[keep], annual[keep]
        last = log_past[:, -1]
        steps = np.diff(log_past, axis=1)
        actual = cube[keep, t] if t < len(years) else np.full((keep.sum(), 12), np.nan)
        for month in range(12):
            rows.append(pd.DataFrame({
                "unit": np.array(units)[keep], "target_year": target, "month": month + 1,
                "actual": actual[:, month], "last_year": past[:, -1, month],
                "average3": past[:, -3:, month].mean(axis=1),
                # Relative to last year's value for the month, so units of any size share one model.
                "level3": log_past[:, -3:, month].mean(axis=1) - last[:, month],
                "level5": log_past[:, :, month].mean(axis=1) - last[:, month],
                "growth1": np.log(annual[:, -1] / annual[:, -2]),
                "growth3": np.log(annual[:, -1] / annual[:, -4]) / 3,
                "autumn": (log_past[:, -1, 8:] - log_past[:, -2, 8:]).mean(axis=1),
                "share": past[:, :, month].sum(axis=1) / annual.sum(axis=1),
                # Typical size of this unit's year-to-year moves, for sizing prediction ranges.
                "volatility": np.median(np.abs(steps), axis=(1, 2)),
                "size": np.log10(annual[:, -1]),
            }))
    return pd.concat(rows, ignore_index=True)


def _models() -> dict:
    prepare = ColumnTransformer([("number", StandardScaler(), NUMERIC), ("month", OneHotEncoder(), ["month"])])
    return {
        "ridge": make_pipeline(prepare, Ridge(alpha=10.0)),
        # Absolute error suits counts with occasional closures and recounting.
        "boosting": HistGradientBoostingRegressor(loss="absolute_error", max_iter=250, learning_rate=0.05,
                                                  max_leaf_nodes=15, min_samples_leaf=200, l2_regularization=1.0, random_state=0),
    }


def predict_year(rows: pd.DataFrame, year: int) -> pd.DataFrame:
    """Forecast one year from models fitted on earlier target years, leaving out the pandemic."""
    train = rows[(rows.target_year < year) & ~rows.target_year.isin(DISRUPTED) & rows.actual.notna()]
    test = rows[rows.target_year == year].copy()
    change = np.clip(np.log1p(train.actual) - np.log1p(train.last_year), -3, 3)
    test["same_month_last_year"] = test.last_year
    test["three_year_average"] = test.average3
    for name, model in _models().items():
        model.fit(train[NUMERIC + ["month"]], change)
        test[name] = np.clip(np.expm1(np.log1p(test.last_year) + model.predict(test[NUMERIC + ["month"]])), 0, None)
    return test


def backtest(rows: pd.DataFrame, years: list[int]) -> pd.DataFrame:
    return pd.concat([predict_year(rows, year) for year in years], ignore_index=True)


def unit_errors(forecasts: pd.DataFrame) -> pd.DataFrame:
    """Share of a unit's annual visits that its monthly forecasts missed by, per method."""
    known = forecasts[forecasts.actual.notna()]
    known = known[known.groupby(["unit", "target_year"]).actual.transform("size").eq(12)]
    key = [known.unit, known.target_year]
    total = known.actual.groupby(key).sum()
    errors = {m: (known[m] - known.actual).abs().groupby(key).sum() / total for m in METHODS}
    return pd.DataFrame(errors)[total > 0].reset_index()


def compare(errors: pd.DataFrame, method: str, baseline: str, draws: int = 2000, seed: int = 0) -> dict:
    """Paired difference in median error, resampling units so repeated years stay together."""
    wide = errors.assign(gap=errors[method] - errors[baseline])
    per_unit = [g.to_numpy() for _, g in wide.groupby("unit")[[method, baseline]]]
    rng = np.random.default_rng(seed)
    gaps = []
    for _ in range(draws):
        sample = np.concatenate([per_unit[i] for i in rng.integers(0, len(per_unit), len(per_unit))])
        median = np.median(sample, axis=0)
        gaps.append(median[0] - median[1])
    low, high = np.quantile(gaps, [0.025, 0.975])
    return dict(method=method, baseline=baseline, median_error=errors[method].median(), baseline_error=errors[baseline].median(),
                difference=errors[method].median() - errors[baseline].median(), low=low, high=high,
                wins=float((wide.gap < 0).mean()), units=len(per_unit), unit_years=len(errors))


def add_ranges(forecasts: pd.DataFrame, method: str, coverage: float = 0.8, scaled: bool = True) -> pd.DataFrame:
    """Prediction ranges sized from errors in earlier test years (split conformal).

    Each error is divided by the square root of the unit's own volatility, so
    steady units get narrower ranges than erratic ones. The square root allows for
    volatility being measured from only five years. The first two years are dropped,
    because they have too few earlier errors to size a range from.
    """
    frame = forecasts[forecasts.actual.notna()].copy()
    frame["scale"] = np.sqrt(np.maximum(frame.volatility, 0.02)) if scaled else 1.0
    frame["score"] = (np.log1p(frame.actual) - np.log1p(frame[method])).abs() / frame.scale
    out = []
    for year in sorted(frame.target_year.unique())[2:]:
        earlier = frame.loc[frame.target_year < year, "score"].to_numpy()
        rank = min(1.0, np.ceil((len(earlier) + 1) * coverage) / len(earlier))
        width = np.quantile(earlier, rank)
        test = frame[frame.target_year == year].copy()
        center = np.log1p(test[method])
        test["low"], test["high"] = np.expm1(center - width * test.scale).clip(lower=0), np.expm1(center + width * test.scale)
        test["covered"] = test.actual.between(test.low, test.high)
        test["relative_width"] = (test.high - test.low) / np.maximum(test[method], 1)
        out.append(test)
    return pd.concat(out, ignore_index=True)


def next_year(rows: pd.DataFrame, history: pd.DataFrame, method: str, coverage: float = 0.8) -> pd.DataFrame:
    """Forecast the first year with no data, with ranges sized from every earlier backtest."""
    year = int(rows.target_year.max())
    if rows.loc[rows.target_year == year, "actual"].notna().any():
        raise ValueError("The last target year already has reported visits")
    result = predict_year(rows, year)
    seen = history[history.actual.notna()]
    score = (np.log1p(seen.actual) - np.log1p(seen[method])).abs() / np.sqrt(np.maximum(seen.volatility, 0.02))
    width = np.quantile(score, coverage) * np.sqrt(np.maximum(result.volatility, 0.02))
    center = np.log1p(result[method])
    result["forecast"] = result[method]
    result["low"], result["high"] = np.expm1(center - width).clip(lower=0), np.expm1(center + width)
    return result[["unit", "target_year", "month", "forecast", "low", "high", "last_year"]]
