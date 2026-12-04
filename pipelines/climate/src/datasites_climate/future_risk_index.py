"""climatedata/future-risk-index: FEMA's National Risk Index Future Risk projections by county (December 2024 release).

Source: FEMA's master datasheet, NRI_Future_Risk_Master_Datasheet_12052024.xlsx, as kept in the public archive
github.com/fulton-ring/nri-future-risk after FEMA took the index offline. FEMA's own pages did not answer this client, so
the workbook comes from that single copy; that it is unaltered from FEMA's is not confirmed.

The workbook has one row per county and 185 hazard columns. They are published long, one row per county, hazard and
projection, with the values as FEMA wrote them:

- Five hazards: coastal flooding (CFLD), drought (DRGT), extreme heat (EXHT), hurricane (HRCN) and wildfire (WFIR).
- For each, a "current" row (the National Risk Index's expected annual loss, risk value, score and ratings) and four
  projections: mid- and late-century, each under lower and higher global warming (hazard multiplier, projected risk
  score and rating, projected annual loss rating, change rating).
- Extreme heat is projected with four climate models (LOCA and NEX-GDDP, 95th and 99th percentile), so it has 16
  projection rows; every other hazard's projections have model "standard", as do all current rows.
- "NA" becomes null. Ratings stay as FEMA wrote them, including "Not Applicable" and "No Rating".
"""

from __future__ import annotations

import io
import re

import polars as pl

URL = (
    "https://raw.githubusercontent.com/fulton-ring/nri-future-risk/main/public/"
    "NRI_Future_Risk_Master_Datasheet_12052024.xlsx"
)
RESOURCES = {"datasheet": URL}

HAZARDS = {
    "CFLD": "coastal-flooding",
    "DRGT": "drought",
    "EXHT": "extreme-heat",
    "HRCN": "hurricane",
    "WFIR": "wildfire",
}
MODELS = {
    "": "standard",
    "L95": "loca-95th",
    "L99": "loca-99th",
    "N95": "nex-95th",
    "N99": "nex-99th",
}
SCENARIOS = {
    "MID_LOWER": "mid-century-lower",
    "MID_HIGHER": "mid-century-higher",
    "LATE_LOWER": "late-century-lower",
    "LATE_HIGHER": "late-century-higher",
}
# published column -> (suffix in the current columns, suffix in the projection columns)
FIELDS = {
    "expected_annual_loss": ("EALT", None),
    "risk_value": ("RISKV", None),
    "risk_score": ("RISKS", "PRISKS"),
    "risk_rating": ("RISKR", "PRISKR"),
    "annual_loss_rating": ("EALR", "PALR"),
    "hazard_multiplier": (None, "HM"),
    "change_rating": (None, "DELTAR"),
}
NUMBERS = {"expected_annual_loss", "risk_value", "risk_score", "hazard_multiplier"}
ID_COLUMNS = ["OBJECTID", "NRI_ID", "STATE", "STATEABBRV", "COUNTY", "STCOFIPS"]
COLUMNS = [
    "county", "hazard", "model", "projection", "state", "county_name", *FIELDS, "status", "source_url",
]  # fmt: skip
MIN_COUNTIES = 3200
PROJECTION = re.compile(
    r"^(?P<hazard>[A-Z]{4})_(?:(?P<model>[LN]9[59])_)?(?P<scenario>(?:MID|LATE)_(?:LOWER|HIGHER))_(?P<field>[A-Z]+)$"
)


def read_sheet(body: bytes) -> pl.DataFrame:
    df = pl.read_excel(io.BytesIO(body), infer_schema_length=0)
    missing = [c for c in ID_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Future Risk Index: columns {missing} are missing")
    return df


def _plan(columns: list[str]) -> list[tuple[str, str, str, dict[str, str]]]:
    """(hazard, model, projection, {published field: workbook column}) for every block of the sheet."""
    blocks: dict[tuple[str, str, str], dict[str, str]] = {}
    current_suffix = {s: f for f, (s, _) in FIELDS.items() if s}
    projected_suffix = {s: f for f, (_, s) in FIELDS.items() if s}
    for col in columns:
        if col in ID_COLUMNS:
            continue
        m = PROJECTION.match(col)
        if m:
            key = (m["hazard"], m["model"] or "", SCENARIOS[m["scenario"]])
            field = projected_suffix.get(m["field"])
        else:
            hazard, _, suffix = col.partition("_")
            key, field = (hazard, "", "current"), current_suffix.get(suffix)
        if key[0] not in HAZARDS or field is None:
            raise ValueError(f"Future Risk Index: unexpected column {col}")
        if field in blocks.setdefault(key, {}):
            raise ValueError(f"Future Risk Index: {col} repeats {key} {field}")
        blocks[key][field] = col
    plan = []
    for (hazard, model, projection), fields in blocks.items():
        wanted = {
            f for f, pair in FIELDS.items() if pair[0 if projection == "current" else 1]
        }
        if set(fields) != wanted:
            raise ValueError(
                f"Future Risk Index: {hazard} {model} {projection} has {sorted(fields)}, expected {sorted(wanted)}"
            )
        plan.append((HAZARDS[hazard], MODELS[model], projection, fields))
    heat = [p for p in plan if p[0] == "extreme-heat" and p[2] != "current"]
    if len(plan) != 5 * 5 + 12 or len(heat) != 16:
        raise ValueError(
            f"Future Risk Index: {len(plan)} column blocks, expected 37 (16 for extreme heat)"
        )
    return plan


def _value(col: str | None, number: bool) -> pl.Expr:
    if col is None:
        return pl.lit(None, pl.Float64 if number else pl.Utf8)
    text = pl.col(col).str.strip_chars()
    if number:
        return (
            pl.when(text.is_null() | text.is_in(["", "NA"]))
            .then(None)
            .otherwise(text)
            .cast(pl.Float64, strict=True)
        )
    return pl.when(text.is_null() | text.is_in(["", "NA"])).then(None).otherwise(text)


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    df = read_sheet(raw["datasheet"])
    if len(df) < MIN_COUNTIES:
        raise ValueError(
            f"Future Risk Index: {len(df)} counties, expected at least {MIN_COUNTIES}"
        )
    county = pl.col("STCOFIPS").str.strip_chars()
    bad = df.filter(
        ~county.str.contains(r"^\d{5}$")
        | (pl.col("NRI_ID").str.strip_chars() != pl.lit("C") + county)
    )
    if len(bad) or df["STCOFIPS"].n_unique() != len(df):
        raise ValueError(
            f"Future Risk Index: county codes are not unique 5-digit codes matching NRI_ID ({len(bad)} bad)"
        )
    frames = [
        df.select(
            county.alias("county"),
            pl.lit(hazard).alias("hazard"),
            pl.lit(model).alias("model"),
            pl.lit(projection).alias("projection"),
            pl.col("STATEABBRV").str.strip_chars().alias("state"),
            pl.col("COUNTY").str.strip_chars().alias("county_name"),
            *[_value(fields.get(name), name in NUMBERS).alias(name) for name in FIELDS],
            pl.lit("original").alias("status"),
            pl.lit(URL).alias("source_url"),
        )
        for hazard, model, projection, fields in _plan(df.columns)
    ]
    return (
        pl.concat(frames)
        .select(COLUMNS)
        .sort("county", "hazard", "model", "projection")
    )
