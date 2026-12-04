"""healthdata/food-insecurity: USDA ERS's national household food insecurity rates, 2001-2024, as published.

Source: ERS's chart file trends.xlsx (Food Security in the U.S., key statistics and graphics). See food_security.py.
"""

from __future__ import annotations

import polars as pl

from .food_security import TRENDS, read_trends

RESOURCES = {"trends": TRENDS}


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    t = read_trends(raw["trends"])
    return t.select(
        pl.lit("households").alias("series"),
        pl.lit("usa").alias("location"),
        pl.col("year").cast(pl.Utf8).alias("date"),
        "food_insecure",
        "very_low",
    )
