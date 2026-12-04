"""healthdata/svi-tract: the tract files of every SVI edition, and 2022's Puerto Rico file. See svi.py."""

from __future__ import annotations

import polars as pl

from . import svi

RESOURCES = {k: v for k, v in svi.RESOURCES.items() if not k.startswith("county-")}


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    return svi.tracts(raw)
