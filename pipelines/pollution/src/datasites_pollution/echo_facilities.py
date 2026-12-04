"""pollutiondata/echo-facilities: EPA ECHO facilities with an enforcement or compliance record.

Source: ECHO_EXPORTER.csv in echo.epa.gov's echo_exporter.zip, which EPA rewrites every week. One row per facility (FRS
registry id) for the 3.2 million facilities ECHO tracks; this dataset keeps those with an inspection or evaluation, an
informal or formal enforcement action, a penalty, a federal enforcement case, a quarter in noncompliance, or a current
violation status: about 340,000. The full file is kept in the raw archive each time it changes.

- Values as EPA published them. Counts are integers, dollars floats, dates ISO (EPA writes MM/DD/YYYY).
- 15,280 facilities have no FRS registry id; facility_id is then their first program id (AIR, NPDES, RCRA, SDWA, TRI,
  GHG, in that order), which is unique among them.
- State is EPA's FAC_STATE, which includes territories, tribal and foreign codes; facilities without one are under
  partition "none".
- No personal contact details are in this file.
"""

from __future__ import annotations

import io
import zipfile

import polars as pl

URL = "https://echo.epa.gov/files/echodownloads/echo_exporter.zip"
RESOURCES = {"exporter": URL}
PROGRAM_IDS = ["AIR_IDS", "NPDES_IDS", "RCRA_IDS", "SDWA_IDS", "TRI_IDS", "GHG_IDS"]
FLAGS = {"AIR_FLAG": "air", "NPDES_FLAG": "water", "SDWIS_FLAG": "drinking_water", "RCRA_FLAG": "hazardous_waste",
         "TRI_FLAG": "toxics_release", "GHG_FLAG": "greenhouse_gas"}  # fmt: skip
TEXT = {
    "FAC_NAME": "name", "FAC_STREET": "street", "FAC_CITY": "city", "FAC_ZIP": "zip", "FAC_COUNTY": "county_name",
    "FAC_FIPS_CODE": "county_fips", "FAC_EPA_REGION": "epa_region", "FAC_COMPLIANCE_STATUS": "compliance_status",
    "FAC_3YR_COMPLIANCE_HISTORY": "compliance_history_3yr", "CAA_COMPLIANCE_STATUS": "air_compliance_status",
    "CWA_COMPLIANCE_STATUS": "water_compliance_status", "RCRA_COMPLIANCE_STATUS": "hazardous_waste_compliance_status",
    "SDWA_COMPLIANCE_STATUS": "drinking_water_compliance_status", "FAC_NAICS_CODES": "naics_codes",
    "FAC_SIC_CODES": "sic_codes", "AIR_IDS": "air_ids", "NPDES_IDS": "npdes_ids", "RCRA_IDS": "rcra_ids",
    "SDWA_IDS": "sdwa_ids", "TRI_IDS": "tri_ids", "GHG_IDS": "ghg_ids", "FEC_CASE_IDS": "case_ids",
}  # fmt: skip
YES = {"FAC_FEDERAL_FLG": "federal", "FAC_INDIAN_CNTRY_FLG": "indian_country", "FAC_MAJOR_FLAG": "major",
       "FAC_ACTIVE_FLAG": "active"}  # fmt: skip
INTS = {
    "FAC_INSPECTION_COUNT": "inspections", "FAC_INFORMAL_COUNT": "informal_actions",
    "FAC_FORMAL_ACTION_COUNT": "formal_actions", "FAC_PENALTY_COUNT": "penalties", "FAC_QTRS_WITH_NC": "quarters_in_noncompliance",
    "FAC_PROGRAMS_WITH_SNC": "programs_with_significant_noncompliance", "FEC_NUMBER_OF_CASES": "federal_cases",
}  # fmt: skip
FLOATS = {
    "FAC_LAT": "latitude", "FAC_LONG": "longitude", "FAC_TOTAL_PENALTIES": "total_penalties",
    "FAC_LAST_PENALTY_AMT": "last_penalty", "FEC_TOTAL_PENALTIES": "federal_case_penalties",
    "TRI_RELEASES_TRANSFERS": "tri_releases_transfers", "GHG_CO2_RELEASES": "ghg_co2e",
}  # fmt: skip
DATES = {
    "FAC_DATE_LAST_INSPECTION": "last_inspection", "FAC_DATE_LAST_INFORMAL_ACTION": "last_informal_action",
    "FAC_DATE_LAST_FORMAL_ACTION": "last_formal_action", "FAC_DATE_LAST_PENALTY": "last_penalty_date",
    "FEC_LAST_CASE_DATE": "last_federal_case",
}  # fmt: skip
COLUMNS = (
    ["facility_id", "registry_id", "state", "name", "street", "city", "zip", "county_name", "county_fips", "epa_region",
     "latitude", "longitude", *YES.values(), *FLAGS.values(), *INTS.values(), "total_penalties", "last_penalty",
     *DATES.values(), "compliance_status", "compliance_history_3yr", "air_compliance_status", "water_compliance_status",
     "hazardous_waste_compliance_status", "drinking_water_compliance_status", "federal_case_penalties",
     "tri_releases_transfers", "ghg_co2e", "naics_codes", "sic_codes", "air_ids", "npdes_ids", "rcra_ids", "sdwa_ids",
     "tri_ids", "ghg_ids", "case_ids"]
)  # fmt: skip
MIN_FACILITIES = 3_000_000  # in the source file
MIN_ROWS = 250_000  # kept


def read_exporter(body: bytes) -> pl.DataFrame:
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        names = [n for n in z.namelist() if n.upper().endswith("ECHO_EXPORTER.CSV")]
        if len(names) != 1:
            raise ValueError(f"ECHO: expected ECHO_EXPORTER.csv in the ZIP, found {z.namelist()}")
        data = z.read(names[0])
    df = pl.read_csv(io.BytesIO(data), infer_schema=False, encoding="utf8-lossy")
    wanted = {"REGISTRY_ID", "FAC_STATE", *PROGRAM_IDS, *FLAGS, *TEXT, *YES, *INTS, *FLOATS, *DATES}
    missing = sorted(wanted - set(df.columns))
    if missing:
        raise ValueError(f"ECHO: columns {missing} are missing")
    if len(df) < MIN_FACILITIES:
        raise ValueError(f"ECHO: {len(df)} facilities, expected at least {MIN_FACILITIES}")
    return df


def _number(col: str, dtype) -> pl.Expr:
    text = pl.col(col).str.strip_chars()
    return pl.when(text.is_null() | (text == "")).then(None).otherwise(text).cast(pl.Float64, strict=True).cast(dtype)


def _text(col: str) -> pl.Expr:
    text = pl.col(col).str.strip_chars()
    return pl.when(text == "").then(None).otherwise(text)


def kept() -> pl.Expr:
    """Facilities with an enforcement or compliance record."""

    def nonzero(c):
        return _number(c, pl.Float64).fill_null(0) != 0

    return (
        nonzero("FAC_INSPECTION_COUNT")
        | nonzero("FAC_INFORMAL_COUNT")
        | nonzero("FAC_FORMAL_ACTION_COUNT")
        | nonzero("FAC_PENALTY_COUNT")
        | nonzero("FAC_TOTAL_PENALTIES")
        | nonzero("FEC_NUMBER_OF_CASES")
        | nonzero("FAC_QTRS_WITH_NC")
        | pl.col("FAC_COMPLIANCE_STATUS").is_in(["Violation Identified", "Significant Violation", "Violation"])
    )


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    df = read_exporter(raw["exporter"])
    df = df.filter(kept())
    registry = _text("REGISTRY_ID")
    out = df.select(
        pl.coalesce([registry, *[_text(c) for c in PROGRAM_IDS]]).alias("facility_id"),
        registry.alias("registry_id"),
        _text("FAC_STATE").fill_null("none").alias("state"),
        *[_text(c).alias(n) for c, n in TEXT.items()],
        *[(_text(c) == "Y").fill_null(False).alias(n) for c, n in YES.items()],
        *[(_text(c) == "Y").fill_null(False).alias(n) for c, n in FLAGS.items()],
        *[_number(c, pl.Int64).alias(n) for c, n in INTS.items()],
        *[_number(c, pl.Float64).alias(n) for c, n in FLOATS.items()],
        *[_text(c).str.strptime(pl.Date, "%m/%d/%Y", strict=True).alias(n) for c, n in DATES.items()],
    ).select(COLUMNS)
    if out["facility_id"].null_count() or out["facility_id"].n_unique() != len(out):
        raise ValueError("ECHO: facility ids are missing or repeat")
    if len(out) < MIN_ROWS:
        raise ValueError(f"ECHO: kept {len(out)} facilities, expected at least {MIN_ROWS}")
    return out.sort("state", "facility_id")
