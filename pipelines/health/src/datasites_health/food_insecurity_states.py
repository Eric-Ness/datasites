"""healthdata/food-insecurity-states: household food insecurity by state, derived from the Census Bureau's December
CPS Food Security Supplement microdata, 2001-2024, the way USDA ERS derives its state table.

Series "annual" is each December's sample; "three-year" pools three Decembers (ERS's method for states; dated by the
last year), within 2001-2009 or within 2010-2024. 2001-2009 have no replicate weights, so no margins of error. See
food_security.py for the derivation and how it was checked against ERS's published numbers.
"""

from __future__ import annotations

import polars as pl

from .food_security import EARLY_YEARS, PUB, REISSUED_WEIGHTS, REP, TRENDS, YEARS, estimates, read_trends, year_frame

RESOURCES = {
    **{f"pub-{y}": url for y, url in PUB.items()},
    **{f"rep-{y}": url for y, url in REP.items()},
    "trends": TRENDS,
}
COLUMNS = ["series", "location", "date", "first_year", "households", "interviewed", "food_insecure",
           "food_insecure_moe", "very_low", "very_low_moe"]  # fmt: skip
TOLERANCE = 0.1  # percentage points between the derived national rate and ERS's (published rounded to 0.1)


def _rows(frame: pl.DataFrame, series: str, first: int, last: int) -> pl.DataFrame:
    by_state = estimates(frame, "location")
    national = estimates(frame.with_columns(pl.lit("usa").alias("location")), "location")
    out = pl.concat([national, by_state])
    if out["check"].max() > 1e-6 and not set(range(first, last + 1)) & REISSUED_WEIGHTS:
        raise ValueError(f"food security {first}-{last}: replicate r0 and HHSUPWGT disagree")
    return out.select(
        pl.lit(series).alias("series"),
        "location",
        pl.lit(str(last)).alias("date"),
        pl.lit(first).alias("first_year"),
        pl.col("households").round(0).cast(pl.Int64),
        pl.col("interviewed").cast(pl.Int64),
        "food_insecure",
        "food_insecure_moe",
        "very_low",
        "very_low_moe",
    )


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    ers = {r["year"]: r for r in read_trends(raw["trends"]).iter_rows(named=True)}
    parts, window = [], []
    for year in YEARS:
        frame = year_frame(year, raw[f"pub-{year}"], raw.get(f"rep-{year}"))
        annual = _rows(frame, "annual", year, year)
        us = annual.filter(location="usa").row(0, named=True)
        for k in ("food_insecure", "very_low"):
            if abs(us[k] - ers[year][k]) > TOLERANCE:
                raise ValueError(f"food security {year}: national {k} {us[k]:.2f}, ERS published {ers[year][k]}")
        parts.append(annual)
        if year == EARLY_YEARS[-1] + 1:
            window = []  # windows never mix the public weights of 2001-2009 with the replicate files' of 2010-2024
        window = [*window[-2:], frame]
        if len(window) == 3:
            parts.append(_rows(pl.concat(window), "three-year", year - 2, year))
    return pl.concat(parts).select(COLUMNS).sort("series", "location", "date")
