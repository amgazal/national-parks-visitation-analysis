import numpy as np
import pandas as pd
import pytest

from src import forecast as fc, recovery as rc


def make_visits(units=30, first=1995, last=2025, seed=0, shock=None):
    """Synthetic parks with a season, slow growth and noise."""
    rng, rows = np.random.default_rng(seed), []
    months = np.arange(1, 13)
    for u in range(units):
        size, peak, noise = 10 ** rng.uniform(3.5, 5.5), rng.integers(3, 10), rng.uniform(.03, .3)
        for year in range(first, last + 1):
            level = size * np.exp(.01 * (year - first)) * (1 + 1.5 * np.cos((months - peak) / 6 * np.pi) ** 2)
            values = level * np.exp(rng.normal(0, noise, 12)) * (shock(year) if shock else 1)
            rows += [(f"P{u:03d}", year, m, int(v)) for m, v in zip(months, values)]
    return pd.DataFrame(rows, columns=["UnitCode", "Year", "Month", "Value"])


@pytest.fixture(scope="module")
def visits():
    return make_visits()


def test_forecasts_never_see_the_year_they_predict_or_anything_later(visits):
    changed = visits.copy()
    changed.loc[changed.Year >= 2015, "Value"] = 7
    kept, altered = (fc.predict_year(fc.make_rows(v, 2002), 2015) for v in (visits, changed))
    assert (kept.actual != altered.actual).any()
    pd.testing.assert_frame_equal(kept[["unit", *fc.METHODS]], altered[["unit", *fc.METHODS]])


def test_units_qualify_on_their_past_only(visits):
    closes = visits[~(visits.UnitCode.eq("P000") & visits.Year.ge(2016))]
    rows = fc.make_rows(closes, 2010)
    assert "P000" in set(rows[rows.target_year == 2016].unit)
    assert "P000" not in set(rows[rows.target_year == 2017].unit)


def test_a_missing_month_is_not_scored_as_zero(visits):
    partial = visits[~(visits.UnitCode.eq("P001") & visits.Year.eq(2015) & visits.Month.eq(7))]
    errors = fc.unit_errors(fc.predict_year(fc.make_rows(partial, 2002), 2015))
    assert "P001" not in set(errors.unit)


def test_ranges_cover_what_they_claim(visits):
    ranges = fc.add_ranges(fc.backtest(fc.make_rows(visits, 2002), list(range(2012, 2020))), "ridge")
    assert ranges.target_year.min() == 2014
    assert ranges.covered.mean() == pytest.approx(.8, abs=.04)
    assert (ranges.low <= ranges.ridge + 1).all() and (ranges.low >= 0).all()


def test_next_year_refuses_a_year_that_already_happened(visits):
    rows = fc.make_rows(visits, 2002)
    history = fc.backtest(rows, [2018, 2019])
    ahead = fc.next_year(rows, history, "ridge")
    assert ahead.target_year.unique().tolist() == [2026] and (ahead.low <= ahead.forecast).all()
    with pytest.raises(ValueError):
        fc.next_year(rows[rows.target_year <= 2025], history, "ridge")


def test_comparison_resamples_units_not_unit_years():
    errors = pd.DataFrame({"unit": np.repeat(list("abcdefgh"), 5), "target_year": list(range(5)) * 8, "boosting": .1, "same_month_last_year": .2})
    result = fc.compare(errors, "boosting", "same_month_last_year", draws=100)
    assert result["units"] == 8 and result["difference"] == pytest.approx(-.1) and result["high"] < 0


def test_recovery_finds_a_real_drop_and_placebos_do_not():
    hit = make_visits(units=60, shock=lambda year: .7 if year >= 2020 else 1)
    annual = rc.yearly_table(hit)
    after = rc.summarize(rc.gaps(annual, 2019, 6), draws=200)
    band = rc.placebos(annual, 6).groupby("years_after").median_gap.agg(["min", "max"])
    assert after.high.max() < -.15
    assert band["min"].min() > -.05


def test_incomplete_years_are_left_out_of_recovery(visits):
    annual = rc.yearly_table(visits[~(visits.UnitCode.eq("P002") & visits.Year.eq(2021) & visits.Month.eq(3))])
    assert np.isnan(annual.loc["P002", 2021])
    assert "P002" not in rc.gaps(annual, 2019, 6).index


def test_seasonal_types_recover_known_groups_and_keep_their_order():
    rng, shapes = np.random.default_rng(1), np.array([[1, 1, 1, 1, 2, 9, 20, 9, 2, 1, 1, 1], [4, 4, 5, 5, 4, 4, 4, 4, 4, 4, 4, 4]], float)
    data = np.vstack([s / s.sum() * np.exp(rng.normal(0, .05, (25, 12))) for s in shapes])
    shares = pd.DataFrame(data / data.sum(1, keepdims=True), columns=range(1, 13), index=[f"U{i}" for i in range(50)])
    types = rc.assign_types(shares, 2)
    assert types.iloc[:25].eq(1).all() and types.iloc[25:].eq(2).all()
    assert rc.choose_types(shares, [2, 4], repeats=8).set_index("types").agreement.idxmax() == 2
