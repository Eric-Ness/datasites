"""Reduce the archived Water Quality Portal results (archive/wqp/, about 449 million rows) to two small files per state.

    python -m datasites_water.wqp_reduce --src D:/datasites-archive [--states 10 44] [--workers 4]

reads   <src>/wqp/ledger.jsonl and the ZIPs it names (one state and date window each; see datasites_core.wqp)
writes  <src>/wqp-summary/files/<sha256>/wqp-sites-<state>.parquet      one row per monitoring location with results
        <src>/wqp-summary/files/<sha256>/wqp-measures-<state>.parquet   per location, measure, fraction, unit and year
        <src>/wqp-summary/ledger.jsonl                                  a row per file, naming the ZIPs it was made from

The publishing pipeline holds every input in memory, so it cannot read the 33 GB of ZIPs; it reads these instead
(archive:wqp-summary/...), after `python -m datasites_core.archive push --src ... wqp-summary` has copied them to R2.
They are derived: rebuild them whenever wqp/ gains files. The same inputs give the same bytes (rows are sorted, and the
parquet has no timestamps), so a rebuild of unchanged input adds no ledger rows.

Sites count every result. Measures keep only MEASURES, in water (ActivityMediaName "Water"), from routine samples
(quality-control activities - blanks, spikes, replicates - are left out), not marked Rejected. A result counts as a
non-detect when its detection condition says so (NON_DETECT); those are counted but kept out of min, median and max.
Units are as reported, so a measure has a row per unit and speciation (nitrate "as N" is not nitrate "as NO3"); nothing
is converted. The only change is writing the litre as L, so "mg/l" and "mg/L" are one unit (UNIT_SPELLINGS).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import polars as pl

DATASET = "wqp"
SUMMARY = "wqp-summary"

SITE = "MonitoringLocationIdentifier"
COLUMNS = [
    SITE, "OrganizationIdentifier", "OrganizationFormalName", "MonitoringLocationName", "ProviderName",
    "ActivityMediaName", "ActivityTypeCode", "ActivityStartDate", "CharacteristicName", "ResultSampleFractionText",
    "MethodSpeciationName", "ResultMeasureValue", "ResultMeasure/MeasureUnitCode", "ResultStatusIdentifier", "ResultDetectionConditionText",
]  # fmt: skip

# measure id -> the portal's CharacteristicName values it covers (see the module doc for what is kept). Chosen from a
# tally of every name in the archive (2026-12-04): the most-measured physical, nutrient, bacteria and metal measures,
# with the names the same thing goes by (retired and current WQX names), plus PFOS and PFOA. Isotope-labelled
# surrogates (13C8-PFOS) are not results. scripts/verify/wqp-measures.json holds the same lists, for the verifier.
MEASURES: dict[str, list[str]] = {
    "temperature": ["Temperature, water"],
    "ph": ["pH"],
    "specific_conductance": ["Specific conductance"],
    "dissolved_oxygen": ["Dissolved oxygen (DO)"],
    "turbidity": ["Turbidity"],
    "total_dissolved_solids": ["Total dissolved solids"],
    "total_suspended_solids": ["Total suspended solids"],
    "chloride": ["Chloride"],
    "secchi_depth": ["Depth, Secchi disk depth"],
    "chlorophyll_a": ["Chlorophyll a"],
    "phosphorus": ["Phosphorus", "Total Phosphorus, mixed forms"],
    "nitrate": ["Nitrate"],
    "nitrate_nitrite": [
        "Nitrate + Nitrite",
        "Inorganic nitrogen (nitrate and nitrite)",
        "Inorganic nitrogen (nitrate and nitrite) ***retired***use Nitrate + Nitrite",
    ],
    "total_nitrogen": [
        "Total Nitrogen, mixed forms",
        "Nitrogen, mixed forms (NH3), (NH4), organic, (NO2) and (NO3)",
        "Total Nitrogen, mixed forms (NH3), (NH4), organic, (NO2) and (NO3)",
        "Nutrient-nitrogen***retired***use TOTAL NITROGEN, MIXED FORMS with speciation AS N",
    ],
    "ammonia": ["Ammonia", "Ammonia and ammonium", "Ammonia-nitrogen"],
    "e_coli": ["Escherichia coli"],
    "enterococcus": ["Enterococcus"],
    "fecal_coliform": ["Fecal Coliform"],
    "lead": ["Lead"],
    "arsenic": ["Arsenic"],
    "mercury": ["Mercury"],
    "pfos": ["Perfluorooctanesulfonate", "Perfluorooctane sulfonic acid", "Perfluorooctanesulfonate (PFOS)"],
    "pfoa": ["Perfluorooctanoic acid", "PFOA ion", "Perfluorooctanoate (anionic form)"],
}

# ResultDetectionConditionText values that mean "not found above the limit". "Present Below Quantification Limit",
# "Detected Not Quantified" and the like were found, so they are not non-detects: their value counts if it is a number.
NON_DETECT: set[str] = {
    "Not Detected", "*Non-detect", "*Not detected", "*Not Detected", "Below Reporting Limit", "Below Detection Limit",
    "Below Method Detection Limit", "Below Sample-specific Detect Limit", "Below System Detection Limit",
    "Not Detected at Detection Limit", "Not Detected at Reporting Limit",
}  # fmt: skip

# litre spelled l or L: one unit ("mg/l" and "mg/L", "cfu/100ml" and "cfu/100mL"); nothing else is respelled
UNIT_SPELLINGS = [(r"/l(\s|$)", "/L${1}"), (r"/100ml(\s|$)", "/100mL${1}")]

SITE_SCHEMA = {
    "site_id": pl.Utf8, "organization_id": pl.Utf8, "organization_name": pl.Utf8, "name": pl.Utf8, "provider": pl.Utf8,
    "results": pl.Int64, "water_results": pl.Int64, "first_date": pl.Utf8, "last_date": pl.Utf8,
    "characteristics": pl.Int64,
}  # fmt: skip
MEASURE_SCHEMA = {
    "site_id": pl.Utf8, "measure": pl.Utf8, "fraction": pl.Utf8, "speciation": pl.Utf8, "unit": pl.Utf8, "year": pl.Int32,
    "results": pl.Int64, "detected": pl.Int64, "non_detects": pl.Int64,
    "min": pl.Float64, "median": pl.Float64, "max": pl.Float64,
}  # fmt: skip


def read_zip(path: Path) -> pl.DataFrame:
    """The ZIP's one CSV, the columns we use, all as text. Fields may hold line breaks inside quotes."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if len(names) != 1:
            raise ValueError(f"{path.name}: expected one file in the ZIP, found {len(names)}")
        body = z.read(names[0])
    header = pl.read_csv(io.BytesIO(body), infer_schema=False, n_rows=0).columns
    if missing := [c for c in COLUMNS if c not in header]:
        raise ValueError(f"{path.name}: columns {missing} are missing")
    return pl.read_csv(io.BytesIO(body), infer_schema=False, quote_char='"', columns=COLUMNS).select(COLUMNS)


def _measure_of() -> dict[str, str]:
    out: dict[str, str] = {}
    for measure, names in MEASURES.items():
        for name in names:
            if name in out:
                raise ValueError(f"{name} is in two measures")
            out[name] = measure
    return out


def site_part(frame: pl.DataFrame) -> pl.DataFrame:
    """One file's per-site tallies; parts from the same state are combined by combine_sites."""
    date = pl.col("ActivityStartDate").str.slice(0, 10)
    return frame.group_by(SITE).agg(
        pl.col("OrganizationIdentifier").drop_nulls().first().alias("organization_id"),
        pl.col("OrganizationFormalName").drop_nulls().first().alias("organization_name"),
        pl.col("MonitoringLocationName").drop_nulls().first().alias("name"),
        pl.col("ProviderName").drop_nulls().first().alias("provider"),
        pl.len().alias("results"),
        pl.col("ActivityMediaName").eq("Water").sum().alias("water_results"),
        date.min().alias("first_date"),
        date.max().alias("last_date"),
        pl.col("CharacteristicName").drop_nulls().unique().alias("names"),
    )


def combine_sites(parts: list[pl.DataFrame]) -> pl.DataFrame:
    if not parts:
        return pl.DataFrame(schema=SITE_SCHEMA)
    joined = pl.concat(parts)
    return (
        joined.group_by(SITE)
        .agg(
            # the organization, name and provider of the latest file holding the site
            pl.col("organization_id").drop_nulls().last(),
            pl.col("organization_name").drop_nulls().last(),
            pl.col("name").drop_nulls().last(),
            pl.col("provider").drop_nulls().last(),
            pl.col("results").sum(),
            pl.col("water_results").sum(),
            pl.col("first_date").min(),
            pl.col("last_date").max(),
            pl.col("names").list.explode(keep_nulls=False, empty_as_null=False).unique().len().alias("characteristics"),
        )
        .rename({SITE: "site_id"})
        .select(list(SITE_SCHEMA))
        .cast(SITE_SCHEMA)  # type: ignore[arg-type]
        .sort("site_id")
    )


def measure_rows(frame: pl.DataFrame, measure_of: dict[str, str]) -> pl.DataFrame:
    """The results that feed measure summaries: chosen characteristics, water, routine, not rejected."""
    kept = frame.filter(
        pl.col("CharacteristicName").is_in(list(measure_of))
        & pl.col("ActivityMediaName").eq("Water")
        & ~pl.col("ActivityTypeCode").fill_null("").str.starts_with("Quality Control")
        & pl.col("ResultStatusIdentifier").fill_null("").ne("Rejected")
        & pl.col("ActivityStartDate").str.contains(r"^\d{4}-")
    )
    # a number only if the whole field is one (no "<0.5" or "ND"); "NaN" and "inf" are not results
    parsed = pl.col("ResultMeasureValue").str.strip_chars().cast(pl.Float64, strict=False)
    value = pl.when(parsed.is_finite()).then(parsed)
    non_detect = pl.col("ResultDetectionConditionText").is_in(list(NON_DETECT))
    unit = pl.col("ResultMeasure/MeasureUnitCode").str.strip_chars().fill_null("")
    for pattern, spelled in UNIT_SPELLINGS:
        unit = unit.str.replace(pattern, spelled)
    return kept.select(
        pl.col(SITE).alias("site_id"),
        pl.col("CharacteristicName").replace_strict(measure_of).alias("measure"),
        pl.col("ResultSampleFractionText").str.strip_chars().fill_null("").alias("fraction"),  # "" when not reported
        pl.col("MethodSpeciationName").str.strip_chars().fill_null("").alias("speciation"),
        unit.alias("unit"),
        pl.col("ActivityStartDate").str.slice(0, 4).cast(pl.Int32).alias("year"),
        pl.when(non_detect).then(None).otherwise(value).alias("value"),
        non_detect.alias("non_detect"),
    )


def summarize_measures(rows: pl.DataFrame) -> pl.DataFrame:
    if rows.is_empty():
        return pl.DataFrame(schema=MEASURE_SCHEMA)
    v = pl.col("value")
    return (
        rows.group_by(["site_id", "measure", "fraction", "speciation", "unit", "year"])
        .agg(
            pl.len().alias("results"),
            v.is_not_null().sum().alias("detected"),
            pl.col("non_detect").sum().alias("non_detects"),
            v.min().alias("min"),
            v.median().alias("median"),
            v.max().alias("max"),
        )
        .cast(MEASURE_SCHEMA)  # type: ignore[arg-type]
        .sort(["site_id", "measure", "fraction", "speciation", "unit", "year"])
    )


def parquet(frame: pl.DataFrame) -> bytes:
    out = io.BytesIO()
    frame.write_parquet(out, compression="zstd", statistics=False)
    return out.getvalue()


def ledger(folder: Path) -> list[dict[str, Any]]:
    path = folder / "ledger.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines() if line] if path.exists() else []


def files_of(src: Path, state: str) -> list[tuple[dict[str, Any], Path]]:
    """The state's ZIPs, the newest row per window, oldest window first."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for row in ledger(src / DATASET):
        if row.get("state") == state and row.get("sha256"):
            rows[row["from"], row["to"]] = row
    # A window split on a later run leaves the wider one behind in the ledger: keep only windows no other one is inside.
    spans = sorted(rows)
    narrow = [s for s in spans if not any(o != s and s[0] <= o[0] and o[1] <= s[1] for o in spans)]
    return [(rows[s], src / DATASET / "files" / rows[s]["sha256"] / rows[s]["name"]) for s in narrow]


def reduce_state(src: Path, state: str) -> dict[str, Any]:
    measure_of = _measure_of()
    sites, measures, sources, total = [], [], [], 0
    for row, path in files_of(src, state):
        frame = read_zip(path)
        if len(frame) != row["rows"]:
            raise ValueError(f"{path.name}: {len(frame)} rows, the ledger says {row['rows']}")
        total += len(frame)
        sites.append(site_part(frame))
        measures.append(measure_rows(frame, measure_of))
        sources.append(row["sha256"])
    site_table = combine_sites(sites)
    measure_table = summarize_measures(pl.concat(measures) if measures else pl.DataFrame())
    if int(site_table["results"].sum() or 0) != total:
        raise AssertionError(f"{state}: site results add to {site_table['results'].sum()}, read {total}")
    return {"state": state, "results": total, "sources": sources, "sites": parquet(site_table), "measures": parquet(measure_table),
            "site_rows": len(site_table), "measure_rows": len(measure_table)}  # fmt: skip


def write(src: Path, done: dict[str, Any]) -> list[dict[str, Any]]:
    folder = src / SUMMARY
    held = {json.dumps(r, sort_keys=True) for r in ledger(folder)}
    out = []
    for kind, rows in (("sites", done["site_rows"]), ("measures", done["measure_rows"])):
        body: bytes = done[kind]
        sha = hashlib.sha256(body).hexdigest()
        name = f"wqp-{kind}-{done['state']}.parquet"
        path = folder / "files" / sha / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(body)
        row = {"name": name, "url": f"derived:{name}", "state": done["state"], "kind": kind, "rows": rows, "sha256": sha,
               "bytes": len(body), "results_read": done["results"], "made_from": hashlib.sha256(",".join(done["sources"]).encode()).hexdigest(),
               "source_files": len(done["sources"])}  # fmt: skip
        if json.dumps(row, sort_keys=True) not in held:
            with (folder / "ledger.jsonl").open("a", encoding="utf8", newline="\n") as fh:
                fh.write(json.dumps(row, sort_keys=True) + "\n")
        out.append(row)
    return out


def states(src: Path) -> list[str]:
    return sorted({r["state"] for r in ledger(src / DATASET) if r.get("state")})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--src", type=Path, required=True)
    parser.add_argument("--states", nargs="+")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    todo = args.states or states(args.src)
    with ProcessPoolExecutor(args.workers) as pool:
        for done in pool.map(reduce_state, [args.src] * len(todo), todo):
            for row in write(args.src, done):
                print(f"{row['name']}: {row['rows']:,} rows, {row['bytes']:,} bytes, from {done['results']:,} results", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
