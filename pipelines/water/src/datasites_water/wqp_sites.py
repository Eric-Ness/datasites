"""waterdata/water-quality-sites: every Water Quality Portal monitoring location with results in the archive.

Counts come from datasites_water.wqp_reduce's per-state site files (every result in archive/wqp/, whatever its medium or
status); location, type, county and HUC from the portal's Station profile, archived beside it (archive/wqp-stations/).
A site the station list no longer has keeps its counts and has no coordinates.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from . import wqp


def resources(ctx: Any) -> dict[str, str]:
    return wqp.resources(ctx, "sites", stations=True)


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    sites = wqp.read_parquets(raw, "wqp-sites-")
    repeated = sites.filter(pl.col("site_id").is_duplicated())
    if len(repeated):
        raise ValueError(f"{repeated['site_id'].n_unique()} sites have results in two states, e.g. {repeated['site_id'][0]}")
    stations = wqp.read_stations(raw)
    joined = sites.join(stations, left_on="site_id", right_on="MonitoringLocationIdentifier", how="left")
    county = pl.col("CountyCode")
    county_known = pl.col("StateCode").eq(pl.col("_fips")) & county.str.contains(r"^\d{3}$") & county.ne("000")
    lat = pl.col("LatitudeMeasure").cast(pl.Float64, strict=True)
    lon = pl.col("LongitudeMeasure").cast(pl.Float64, strict=True)
    placed = lat.is_between(-90, 90) & lon.is_between(-180, 180) & ~(lat.eq(0) & lon.eq(0))
    huc = pl.col("HUCEightDigitCode")
    return joined.select(
        "site_id",
        "name",
        pl.col("MonitoringLocationTypeName").alias("site_type"),
        "organization_id",
        "organization_name",
        "provider",
        wqp.region(pl.col("_fips")),
        pl.when(county_known).then(pl.col("_fips") + county).alias("county_fips"),
        pl.when(huc.str.contains(r"^\d{8}$")).then(huc).alias("huc8"),
        pl.when(placed).then(lat).alias("latitude"),
        pl.when(placed).then(lon).alias("longitude"),
        pl.when(placed).then(pl.col("HorizontalCoordinateReferenceSystemDatumName")).alias("datum"),
        "results",
        "water_results",
        "characteristics",
        pl.col("first_date").str.to_date("%Y-%m-%d", strict=False),
        pl.col("last_date").str.to_date("%Y-%m-%d", strict=False),
    ).sort("site_id")
