"""How far visits are from their pre-pandemic level, judged against ordinary drift.

Visits move over six years even when nothing unusual happens. So the same
calculation is repeated for earlier periods with no pandemic in them. Only a gap
outside that placebo range is described as unusual. This compares periods. It
does not show what caused a gap at any single unit.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.metrics import adjusted_rand_score, silhouette_score

BASE_YEARS = 3


def yearly_table(visits: pd.DataFrame) -> pd.DataFrame:
    """Annual visits by unit and year, blank unless all twelve months were reported."""
    annual = visits.groupby(["UnitCode", "Year"]).Value.agg(["sum", "size"])
    return annual["sum"].where(annual["size"].eq(12)).unstack("Year")


def gaps(annual: pd.DataFrame, base_end: int, horizon: int, minimum: float = 10_000) -> pd.DataFrame:
    """Each unit's change from its three-year base, for the following years."""
    base = annual.loc[:, base_end - BASE_YEARS + 1:base_end]
    after = annual.loc[:, base_end + 1:base_end + horizon]
    keep = base.notna().all(axis=1) & after.notna().all(axis=1) & (base.mean(axis=1) >= minimum)
    result = after[keep].div(base[keep].mean(axis=1), axis=0) - 1
    result.columns = [year - base_end for year in result.columns]
    return result


def summarize(gap: pd.DataFrame, draws: int = 2000, seed: int = 0) -> pd.DataFrame:
    values = gap.to_numpy()
    picks = np.random.default_rng(seed).integers(0, len(values), (draws, len(values)))
    medians = np.median(values[picks], axis=1)
    return pd.DataFrame({"years_after": gap.columns, "median_gap": np.median(values, axis=0), "low": np.quantile(medians, .025, axis=0),
                         "high": np.quantile(medians, .975, axis=0), "share_below": (values < 0).mean(axis=0), "units": len(values)})


def placebos(annual: pd.DataFrame, horizon: int, last_clean_year: int = 2019) -> pd.DataFrame:
    """The same summary for every earlier base period whose follow-up ends before the pandemic."""
    first = int(annual.columns.min()) + BASE_YEARS - 1
    runs = [summarize(gaps(annual, end, horizon), draws=200).assign(base_end=end) for end in range(first, last_clean_year - horizon + 1)]
    return pd.concat(runs, ignore_index=True)


def seasonal_shares(visits: pd.DataFrame, start: int, end: int, minimum: float = 10_000) -> pd.DataFrame:
    """Average share of the year that falls in each month, one row per unit."""
    window = visits[visits.Year.between(start, end)]
    table = window.pivot_table(index=["UnitCode", "Year"], columns="Month", values="Value")
    totals = table.sum(axis=1)
    shares = table[table.notna().all(axis=1) & totals.ge(minimum)].div(totals, axis=0).dropna()
    years = shares.groupby("UnitCode").size()
    return shares.groupby("UnitCode").mean().loc[years.eq(end - start + 1)]


def choose_types(shares: pd.DataFrame, options=range(2, 8), repeats: int = 40, seed: int = 0) -> pd.DataFrame:
    """Separation and repeatability of each number of seasonal types.

    Repeatability refits on random 80% samples and asks whether the units land in
    the same groups. A split that looks tidy once but moves around is not a type.
    """
    data, rng, rows = np.sqrt(shares.to_numpy()), np.random.default_rng(seed), []
    for k in options:
        full = KMeans(k, n_init=20, random_state=seed).fit(data)
        agreement = []
        for _ in range(repeats):
            sample = rng.choice(len(data), int(len(data) * .8), replace=False)
            refit = KMeans(k, n_init=5, random_state=seed).fit(data[sample])
            agreement.append(adjusted_rand_score(full.labels_, refit.predict(data)))
        rows.append(dict(types=k, silhouette=silhouette_score(data, full.labels_), agreement=np.mean(agreement), worst=np.quantile(agreement, .1)))
    return pd.DataFrame(rows)


def assign_types(shares: pd.DataFrame, k: int, seed: int = 0) -> pd.Series:
    """Type numbers ordered from most to least concentrated in the peak three months."""
    data = np.sqrt(shares.to_numpy())
    labels = KMeans(k, n_init=20, random_state=seed).fit_predict(data)
    peak = [np.sort(shares[labels == i].mean().to_numpy())[-3:].sum() for i in range(k)]
    order = {old: new + 1 for new, old in enumerate(np.argsort(peak)[::-1])}
    return pd.Series([order[x] for x in labels], index=shares.index, name="type")
