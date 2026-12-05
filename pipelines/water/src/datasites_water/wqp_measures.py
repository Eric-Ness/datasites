"""waterdata/water-quality-measures: yearly summaries of key water quality measures per monitoring location.

From datasites_water.wqp_reduce's per-state measure files: which characteristics make up each measure, and which results
count (water, routine samples, not rejected; non-detects counted apart), are set out there.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from . import wqp


def resources(ctx: Any) -> dict[str, str]:
    return wqp.resources(ctx, "measures", stations=False)


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    table = wqp.read_parquets(raw, "wqp-measures-")
    table = table.with_columns(wqp.region(pl.col("_fips")))
    return table.select(
        "site_id", "measure", "fraction", "speciation", "unit", "year", "region",
        (pl.col("region") + "-" + pl.col("measure").str.replace_all("_", "-")).alias("region_measure"),
        "results", "detected", "non_detects", "min", "median", "max",
    ).sort(["site_id", "measure", "fraction", "speciation", "unit", "year"])  # fmt: skip
