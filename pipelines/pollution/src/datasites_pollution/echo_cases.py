"""pollutiondata/echo-cases: EPA civil enforcement cases from ECHO (ICIS-FE&C), one row per case.

Source: case_downloads.zip on echo.epa.gov, rewritten by EPA every week. CASE_ENFORCEMENTS gives the case; penalties,
programs, statutes, facilities and settlement dates are joined from CASE_PENALTIES, CASE_PROGRAMS, CASE_LAW_SECTIONS,
CASE_FACILITIES and CASE_ENFORCEMENT_CONCLUSIONS.

Left out on purpose: CASE_DEFENDANTS (names of defendants, who can be private individuals) and the free-text
ENF_SUMMARY_TEXT, which can name them too. case_name is EPA's own case title, as ECHO shows it.

- Every case in the file is EPA-led; STATE_CODE is blank throughout, so states come from the case's facilities.
- Dollars as EPA published them; blank is null. Dates ISO (EPA writes MM/DD/YYYY).
- Multi-valued fields (programs, statutes, facilities, states) are sorted and joined with "; ".
"""

from __future__ import annotations

import io
import zipfile

import polars as pl

URL = "https://echo.epa.gov/files/echodownloads/case_downloads.zip"
RESOURCES = {"cases": URL}
MIN_CASES = 120_000
COLUMNS = [
    "case_number", "fiscal_year", "activity_id", "case_name", "region", "case_type", "status", "status_date",
    "outcome", "doj_docket", "penalty_assessed", "cost_recovery", "compliance_action_cost", "federal_penalty",
    "state_local_penalty", "sep_cost", "penalty_collected", "first_settlement_entered", "programs", "statutes",
    "facility_count", "registry_ids", "facility_states", "voluntary_disclosure", "multimedia",
]  # fmt: skip


def _read(z: zipfile.ZipFile, name: str, columns: list[str]) -> pl.DataFrame:
    df = pl.read_csv(io.BytesIO(z.read(name)), infer_schema=False, encoding="utf8-lossy")
    missing = [c for c in columns if c not in df.columns]
    if missing:
        raise ValueError(f"ECHO cases: {name} lacks {missing}")
    return df.select([pl.col(c).str.strip_chars().replace("", None).alias(c) for c in columns])


def _money(col: str) -> pl.Expr:
    return pl.col(col).cast(pl.Float64, strict=True)


def _date(col: str) -> pl.Expr:
    return pl.col(col).str.strptime(pl.Date, "%m/%d/%Y", strict=True)


def _joined(df: pl.DataFrame, col: str, name: str) -> pl.DataFrame:
    return (
        df.drop_nulls(col)
        .group_by("ACTIVITY_ID")
        .agg(pl.col(col).unique().sort().str.join("; ").alias(name))
    )


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw["cases"])) as z:
        cases = _read(z, "CASE_ENFORCEMENTS.csv", [
            "ACTIVITY_ID", "CASE_NUMBER", "CASE_NAME", "REGION_CODE", "FISCAL_YEAR", "ACTIVITY_TYPE_DESC",
            "ACTIVITY_STATUS_DESC", "ACTIVITY_STATUS_DATE", "ENF_OUTCOME_DESC", "DOJ_DOCKET_NMBR",
            "TOTAL_PENALTY_ASSESSED_AMT", "TOTAL_COST_RECOVERY_AMT", "TOTAL_COMP_ACTION_AMT",
            "VOLUNTARY_SELF_DISCLOSURE_FLAG", "MULTIMEDIA_FLAG",
        ])  # fmt: skip
        penalties = _read(z, "CASE_PENALTIES.csv", [
            "ACTIVITY_ID", "FED_PENALTY", "ST_LCL_PENALTY", "TOTAL_SEP", "PENALTY_COLLECTED_AMT",
        ])  # fmt: skip
        programs = _read(z, "CASE_PROGRAMS.csv", ["ACTIVITY_ID", "PROGRAM_DESC"])
        laws = _read(z, "CASE_LAW_SECTIONS.csv", ["ACTIVITY_ID", "STATUTE_CODE"])
        facilities = _read(z, "CASE_FACILITIES.csv", ["ACTIVITY_ID", "REGISTRY_ID", "STATE_CODE"])
        conclusions = _read(z, "CASE_ENFORCEMENT_CONCLUSIONS.csv", ["ACTIVITY_ID", "SETTLEMENT_ENTERED_DATE"])
    if len(cases) < MIN_CASES or cases["CASE_NUMBER"].null_count() or cases["CASE_NUMBER"].n_unique() != len(cases):
        raise ValueError(f"ECHO cases: {len(cases)} cases, or case numbers missing or repeated")
    if penalties["ACTIVITY_ID"].n_unique() != len(penalties):
        raise ValueError("ECHO cases: a case has more than one penalty row")
    facility_counts = facilities.group_by("ACTIVITY_ID").agg(pl.len().alias("facility_count"))
    settled = conclusions.drop_nulls("SETTLEMENT_ENTERED_DATE").group_by("ACTIVITY_ID").agg(
        _date("SETTLEMENT_ENTERED_DATE").min().alias("first_settlement_entered")
    )
    out = (
        cases.join(penalties, on="ACTIVITY_ID", how="left")
        .join(_joined(programs, "PROGRAM_DESC", "programs"), on="ACTIVITY_ID", how="left")
        .join(_joined(laws, "STATUTE_CODE", "statutes"), on="ACTIVITY_ID", how="left")
        .join(_joined(facilities, "REGISTRY_ID", "registry_ids"), on="ACTIVITY_ID", how="left")
        .join(_joined(facilities, "STATE_CODE", "facility_states"), on="ACTIVITY_ID", how="left")
        .join(facility_counts, on="ACTIVITY_ID", how="left")
        .join(settled, on="ACTIVITY_ID", how="left")
    )
    return out.select(
        pl.col("CASE_NUMBER").alias("case_number"),
        pl.col("FISCAL_YEAR").alias("fiscal_year"),
        pl.col("ACTIVITY_ID").cast(pl.Int64).alias("activity_id"),
        pl.col("CASE_NAME").alias("case_name"),
        pl.col("REGION_CODE").alias("region"),
        pl.col("ACTIVITY_TYPE_DESC").alias("case_type"),
        pl.col("ACTIVITY_STATUS_DESC").alias("status"),
        _date("ACTIVITY_STATUS_DATE").alias("status_date"),
        pl.col("ENF_OUTCOME_DESC").alias("outcome"),
        pl.col("DOJ_DOCKET_NMBR").alias("doj_docket"),
        _money("TOTAL_PENALTY_ASSESSED_AMT").alias("penalty_assessed"),
        _money("TOTAL_COST_RECOVERY_AMT").alias("cost_recovery"),
        _money("TOTAL_COMP_ACTION_AMT").alias("compliance_action_cost"),
        _money("FED_PENALTY").alias("federal_penalty"),
        _money("ST_LCL_PENALTY").alias("state_local_penalty"),
        _money("TOTAL_SEP").alias("sep_cost"),
        _money("PENALTY_COLLECTED_AMT").alias("penalty_collected"),
        "first_settlement_entered",
        "programs",
        "statutes",
        pl.col("facility_count").fill_null(0).cast(pl.Int64),
        "registry_ids",
        "facility_states",
        (pl.col("VOLUNTARY_SELF_DISCLOSURE_FLAG") == "Y").fill_null(False).alias("voluntary_disclosure"),
        (pl.col("MULTIMEDIA_FLAG") == "Y").fill_null(False).alias("multimedia"),
    ).sort("fiscal_year", "case_number")
