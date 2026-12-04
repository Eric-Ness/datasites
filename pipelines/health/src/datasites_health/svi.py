"""healthdata/svi-county and healthdata/svi-tract: CDC/ATSDR Social Vulnerability Index, every edition (2000-2022).

Source: each edition's national CSVs from svi.cdc.gov, one by county and one by census tract, plus 2022's Puerto Rico
tract file, which CDC ranks within Puerto Rico. The overall rank and the four theme ranks are kept as CDC published them
(percentile ranks from 0 to 1); nothing is recalculated.

- Column names change by edition: 2000 has USTP and USG1TP-USG4TP (and a second header row of later names, skipped),
  2010 has R_PL_THEMES and R_PL_THEME1-4, and 2014 on have RPL_THEMES and RPL_THEME1-4.
- -999 (no value: usually an unpopulated tract) becomes null.
- Tracts are the census tracts of the edition's decade (2000, 2010 or 2020); ids are checked to be 11 digits, and
  counties 5, and unique in each file.
"""

from __future__ import annotations

import io

import polars as pl

BASE = "https://svi.cdc.gov/Documents/Data"
YEARS = [2000, 2010, 2014, 2016, 2018, 2020, 2022]
TRACT_FILES = {y: f"{BASE}/{y}/csv/states/SVI_{y}_US.csv" for y in YEARS}
COUNTY_FILES = {
    y: f"{BASE}/{y}/csv/states_counties/SVI_{y}_US_county.csv" for y in YEARS
}
PUERTO_RICO = {2022: f"{BASE}/2022/csv/states/PuertoRico.csv"}
RESOURCES = {
    **{f"tract-{y}": u for y, u in TRACT_FILES.items()},
    **{f"county-{y}": u for y, u in COUNTY_FILES.items()},
    **{f"puerto-rico-{y}": u for y, u in PUERTO_RICO.items()},
}
THEMES = ["overall", "socioeconomic", "household", "minority", "housing_transportation"]
RANK_COLUMNS = {
    2000: ["USTP", "USG1TP", "USG2TP", "USG3TP", "USG4TP"],
    2010: ["R_PL_THEMES", "R_PL_THEME1", "R_PL_THEME2", "R_PL_THEME3", "R_PL_THEME4"],
}
LATER = ["RPL_THEMES", "RPL_THEME1", "RPL_THEME2", "RPL_THEME3", "RPL_THEME4"]
MIN_ROWS = {"tract": 60000, "county": 3100, "puerto-rico": 900}


def ranks(year: int) -> list[str]:
    return RANK_COLUMNS.get(year, LATER)


def read(name: str, body: bytes) -> pl.DataFrame:
    df = pl.read_csv(io.BytesIO(body), infer_schema=False, encoding="utf8")
    if (
        df.columns[0] == "STATE_FIPS" and len(df) and df.row(0)[0] == "ST"
    ):  # 2000: a second header row of later names
        df = df.slice(1)
    return df.with_columns(pl.all().str.strip_chars())


def _rank(col: str) -> pl.Expr:
    return (
        pl.when(pl.col(col).is_in(["-999", "-999.0"]))
        .then(None)
        .otherwise(pl.col(col))
        .cast(pl.Float64, strict=True)
    )


def _population(year: int, cols: list[str]) -> pl.Expr:
    col = "Totpop2000" if year == 2000 else "E_TOTPOP"
    if col not in cols:
        raise ValueError(f"SVI {year}: no {col} column")
    return pl.col(col).cast(pl.Float64, strict=True).round(0).cast(pl.Int64)


def _checked(
    df: pl.DataFrame, kind: str, year: int, id_col: str, digits: int
) -> pl.DataFrame:
    where = f"SVI {year} {kind}"
    if len(df) < MIN_ROWS[kind]:
        raise ValueError(f"{where}: {len(df)} rows, expected at least {MIN_ROWS[kind]}")
    if not df[id_col].str.contains(rf"^\d{{{digits}}}$").all() or df[
        id_col
    ].n_unique() != len(df):
        raise ValueError(f"{where}: {id_col} is not a unique {digits}-digit code")
    for t in THEMES:
        bad = df.filter((pl.col(t) < 0) | (pl.col(t) > 1))
        if len(bad):
            raise ValueError(f"{where}: {t} outside 0-1, e.g. {bad.row(0)}")
    return df


def read_tracts(year: int, body: bytes, kind: str = "tract") -> pl.DataFrame:
    df = read(f"{kind}-{year}", body)
    missing = [c for c in [*ranks(year), "FIPS", "COUNTY"] if c not in df.columns]
    if missing:
        raise ValueError(f"SVI {year} {kind}: columns {missing} are missing")
    abbr = "STATE_ABBR" if "STATE_ABBR" in df.columns else "ST_ABBR"
    out = df.select(
        pl.lit(year, pl.Int64).alias("edition"),
        pl.col("FIPS").str.zfill(11).alias("tract"),
        pl.col(abbr).alias("state"),
        pl.col("COUNTY").alias("county"),
        pl.lit("Puerto Rico" if kind == "puerto-rico" else "United States").alias(
            "ranked_within"
        ),
        _population(year, df.columns).alias("population"),
        *[_rank(c).alias(t) for c, t in zip(ranks(year), THEMES, strict=True)],
        pl.lit("original").alias("status"),
        pl.lit((PUERTO_RICO if kind == "puerto-rico" else TRACT_FILES)[year]).alias(
            "source_url"
        ),
    )
    return _checked(out, kind, year, "tract", 11)


def read_counties(year: int, body: bytes) -> pl.DataFrame:
    df = read(f"county-{year}", body)
    fips = "STCOFIPS" if year == 2000 else "FIPS"
    missing = [c for c in [*ranks(year), fips] if c not in df.columns]
    if missing:
        raise ValueError(f"SVI {year} county: columns {missing} are missing")
    out = df.select(
        pl.col(fips).str.zfill(5).alias("fips"),
        pl.lit(str(year)).alias("date"),
        _population(year, df.columns).alias("population"),
        *[_rank(c).alias(t) for c, t in zip(ranks(year), THEMES, strict=True)],
    )
    return _checked(out, "county", year, "fips", 5)


def tracts(raw: dict[str, bytes]) -> pl.DataFrame:
    frames = [read_tracts(y, raw[f"tract-{y}"]) for y in YEARS]
    frames += [
        read_tracts(y, raw[f"puerto-rico-{y}"], "puerto-rico") for y in PUERTO_RICO
    ]
    return pl.concat(frames)


def counties(raw: dict[str, bytes]) -> pl.DataFrame:
    table = pl.concat([read_counties(y, raw[f"county-{y}"]) for y in YEARS])
    return table.select(
        pl.lit("svi").alias("series"),
        ("us-county-" + pl.col("fips")).alias("location"),
        "date",
        "population",
        *THEMES,
    )
