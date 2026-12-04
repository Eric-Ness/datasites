"""healthdata/svi-county: the county files of every SVI edition. See svi.py."""

from __future__ import annotations

import polars as pl

from . import svi

RESOURCES = {k: v for k, v in svi.RESOURCES.items() if k.startswith("county-")}


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    return svi.counties(raw)
