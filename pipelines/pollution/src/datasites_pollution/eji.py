"""pollutiondata/environmental-justice-index: CDC/ATSDR Environmental Justice Index by census tract, 2022 and 2024 editions.

Source: each edition's national CSV, zipped, from eji.cdc.gov. The index and its module and domain ranks are kept as
CDC published them (percentile ranks from 0 to 1, rounded by CDC to four digits); nothing is recalculated.

- Tracts are 2010 tracts in the 2022 edition and 2020 tracts in 2024. The 2022 file drops leading zeros from GEOID, so
  the tract id is rebuilt from the state, county and tract codes (and checked against AFFGEOID). In 2024 GEOID uses
  Connecticut's 2022 planning-region codes (as do COUNTYFP and the AFFGEOID); GEOID_2020 keeps its old county codes and is
  published as tract_2020.
- 480 unpopulated tracts of 2022 have no state abbreviation; it is taken from their state code.
- Missing values are empty in 2022 and -999 in 2024; both become null.
- Ranks are relative to the edition: they compare tracts within one edition, not years.
"""

from __future__ import annotations

import io
import zipfile

import polars as pl

EDITIONS = {
    2022: "https://eji.cdc.gov/Documents/Data/2022/2022_CSV/EJI_2022_United_States_CSV.zip",
    2024: "https://eji.cdc.gov/Documents/Data/2024/2024_CSV/EJI_2024_United_States_CSV.zip",
}
RESOURCES = {f"eji-{year}": url for year, url in EDITIONS.items()}
MIN_ROWS = {2022: 70000, 2024: 84000}

# published name -> CDC column; columns a given edition lacks are null
RANKS = {
    "eji": "RPL_EJI",
    "social_environmental": "RPL_SER",
    "environmental_burden": "RPL_EBM",
    "social_vulnerability": "RPL_SVM",
    "health_vulnerability": "RPL_HVM",
    "eji_with_climate": "RPL_EJI_CBM",
    "climate_burden": "RPL_CBM",
    "air_pollution": "RPL_EBM_DOM1",
    "hazardous_sites": "RPL_EBM_DOM2",
    "built_environment": "RPL_EBM_DOM3",
    "transportation": "RPL_EBM_DOM4",
    "water_pollution": "RPL_EBM_DOM5",
    "minority_status": "RPL_SVM_DOM1",
    "socioeconomic_status": "RPL_SVM_DOM2",
    "household_characteristics": "RPL_SVM_DOM3",
    "housing_type": "RPL_SVM_DOM4",
}
COLUMNS = [
    "edition", "tract", "tract_2020", "state", "county", "population", *RANKS, "health_flags", "status", "source_url",
]  # fmt: skip


def read_csv(year: int, body: bytes) -> pl.DataFrame:
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        names = [n for n in z.namelist() if n.endswith(f"EJI_{year}_United_States.csv")]
        if len(names) != 1:
            raise ValueError(
                f"EJI {year}: expected one national CSV in the ZIP, found {z.namelist()}"
            )
        data = z.read(names[0])
    return pl.read_csv(io.BytesIO(data), infer_schema=False, encoding="utf8")


def _number(name: str | None, dtype) -> pl.Expr:
    if name is None:
        return pl.lit(None, dtype)
    text = pl.col(name).str.strip_chars()
    return (
        pl.when(text.is_in(["", "-999"]) | text.is_null())
        .then(None)
        .otherwise(text)
        .cast(dtype, strict=True)
    )


def read_edition(year: int, body: bytes) -> pl.DataFrame:
    df = read_csv(year, body)
    present = set(df.columns)
    wanted = {
        "STATEFP",
        "COUNTYFP",
        "TRACTCE",
        "AFFGEOID",
        "GEOID",
        "COUNTY",
        "E_TOTPOP",
        "F_HVM",
    } | ({c for c in RANKS.values() if not c.endswith("CBM") or year >= 2024})
    missing = sorted(wanted - present)
    if missing:
        raise ValueError(f"EJI {year}: columns {missing} are missing")
    abbr = "StateAbbr" if "StateAbbr" in present else "STATEABBR"
    built = (
        pl.col("STATEFP").str.strip_chars().str.zfill(2)
        + pl.col("COUNTYFP").str.strip_chars().str.zfill(3)
        + pl.col("TRACTCE").str.strip_chars().str.zfill(6)
    )
    if year == 2022:
        tract, tract_2020 = built, pl.lit(None, pl.Utf8)
        bad = df.filter(pl.col("AFFGEOID").str.slice(-11) != built)
    else:
        tract, tract_2020 = (
            pl.col("GEOID").str.strip_chars(),
            pl.col("GEOID_2020").str.strip_chars(),
        )
        bad = df.filter(
            (pl.col("GEOID").str.strip_chars() != built)
            | (pl.col("GEOID_2020").str.slice(0, 2) != built.str.slice(0, 2))
        )
    if len(bad):
        raise ValueError(
            f"EJI {year}: {len(bad)} tract codes disagree with their parts, e.g. {bad.row(0)[:6]}"
        )
    # 480 tracts of 2022 (unpopulated ones) have no abbreviation; their state code names it in the other rows
    codes = df.select(
        fips=pl.col("STATEFP").str.strip_chars().str.zfill(2),
        abbr=pl.col(abbr).str.strip_chars(),
    )
    known = codes.filter(pl.col("abbr").fill_null("") != "").unique()
    if known["fips"].n_unique() != len(known):
        raise ValueError(f"EJI {year}: a state code has two abbreviations")
    lookup = dict(known.iter_rows())
    unknown = set(codes["fips"]) - set(lookup)
    if unknown:
        raise ValueError(
            f"EJI {year}: no abbreviation for state codes {sorted(unknown)}"
        )
    df = df.with_columns(
        pl.col("STATEFP")
        .str.strip_chars()
        .str.zfill(2)
        .replace_strict(lookup)
        .alias(abbr)
    )
    out = df.select(
        pl.lit(year, pl.Int64).alias("edition"),
        tract.alias("tract"),
        tract_2020.alias("tract_2020"),
        pl.col(abbr).str.strip_chars().alias("state"),
        pl.col("COUNTY").str.strip_chars().alias("county"),
        _number("E_TOTPOP", pl.Float64).cast(pl.Int64).alias("population"),
        *[
            _number(col if col in present else None, pl.Float64).alias(name)
            for name, col in RANKS.items()
        ],
        _number("F_HVM", pl.Float64).cast(pl.Int64).alias("health_flags"),
        pl.lit("original").alias("status"),
        pl.lit(EDITIONS[year]).alias("source_url"),
    )
    if len(out) < MIN_ROWS[year]:
        raise ValueError(
            f"EJI {year}: {len(out)} tracts, expected at least {MIN_ROWS[year]}"
        )
    if (
        out["tract"].n_unique() != len(out)
        or not out["tract"].str.contains(r"^\d{11}$").all()
    ):
        raise ValueError(f"EJI {year}: tract ids are not unique 11-digit codes")
    return out


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    return pl.concat(
        [read_edition(year, raw[f"eji-{year}"]) for year in EDITIONS]
    ).select(COLUMNS)
