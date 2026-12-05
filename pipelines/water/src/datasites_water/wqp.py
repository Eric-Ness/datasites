"""Shared by waterdata/water-quality-sites and water-quality-measures: the Water Quality Portal, from the archive.

Inputs, all in the bucket's archive/ (datasites_core.archive):
  wqp-summary   per-state parquet files that datasites_water.wqp_reduce made from archive/wqp/ (the portal's results)
  wqp-stations  per-state ZIPs of the portal's Station profile: coordinates, site type, county and HUC
Both are read through archive: resource URLs, so a run downloads nothing from the portal.
"""

from __future__ import annotations

import io
import zipfile
from typing import Any

import polars as pl

from datasites_core import geo
from datasites_core.archive import load_ledger

SUMMARY = "wqp-summary"
STATIONS = "wqp-stations"

STATION_COLUMNS = [
    "MonitoringLocationIdentifier", "MonitoringLocationTypeName", "HUCEightDigitCode", "LatitudeMeasure",
    "LongitudeMeasure", "HorizontalCoordinateReferenceSystemDatumName", "CountryCode", "StateCode", "CountyCode",
]  # fmt: skip


def _latest(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.get("sha256"):
            out[row["name"]] = row  # the ledger is oldest first
    return out


def resources(ctx: Any, kind: str, *, stations: bool) -> dict[str, str]:
    """name -> archive:<dataset>/<url> for each state's summary file of this kind (and its station list)."""
    out = {name.removesuffix(".parquet"): f"archive:{SUMMARY}/{row['url']}" for name, row in _latest(load_ledger(ctx.store, SUMMARY)).items() if row["kind"] == kind}
    if not out:
        raise ValueError(f"archive/{SUMMARY}/ has no {kind} files: run datasites_water.wqp_reduce and push them")
    if stations:
        held = _latest(load_ledger(ctx.store, STATIONS))
        if not held:
            raise ValueError(f"archive/{STATIONS}/ is empty: fetch it with datasites_core.wqp --stations and push it")
        out |= {name.removesuffix(".zip"): f"archive:{STATIONS}/{row['url']}" for name, row in held.items()}
    return dict(sorted(out.items()))


def states() -> dict[str, str]:
    """State FIPS -> USPS code, for the states and territories in the registry."""
    return {p["fips"]: p["usps"] for p in geo.load().values() if p["level"] == "us-state"}


def state_of(name: str) -> str:
    return name.rsplit("-", 1)[-1]


def read_parquets(raw: dict[str, bytes], prefix: str) -> pl.DataFrame:
    parts = []
    usps = states()
    for name in sorted(raw):
        if not name.startswith(prefix):
            continue
        fips = state_of(name)
        if fips not in usps:
            raise ValueError(f"{name}: state {fips} is not in the registry")
        parts.append(pl.read_parquet(io.BytesIO(raw[name])).with_columns(pl.lit(fips).alias("_fips")))
    if not parts:
        raise ValueError(f"no {prefix} files")
    return pl.concat(parts)


def read_stations(raw: dict[str, bytes]) -> pl.DataFrame:
    parts = []
    for name in sorted(raw):
        if not name.startswith("wqp-stations-"):
            continue
        with zipfile.ZipFile(io.BytesIO(raw[name])) as z:
            (member,) = z.namelist()
            body = z.read(member)
        parts.append(pl.read_csv(io.BytesIO(body), infer_schema=False, columns=STATION_COLUMNS).select(STATION_COLUMNS))
    if not parts:
        raise ValueError("no station files")
    # A site listed twice (by two providers, or in two states' answers) keeps the listing that has coordinates.
    return (
        pl.concat(parts)
        .sort(pl.col("LatitudeMeasure").is_null(), maintain_order=True)
        .unique(subset="MonitoringLocationIdentifier", keep="first", maintain_order=True)
    )


def region(fips: pl.Expr) -> pl.Expr:
    return ("us-" + fips.replace_strict(states(), default=None).str.to_lowercase()).alias("region")
