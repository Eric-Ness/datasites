import io
import json
from dataclasses import replace

import polars as pl
import pytest

from datasites_climate.noaa_gml_co2 import transform
from datasites_core.contracts import Checks, Column, Contract, Source
from datasites_core.outputs import build_series_outputs, content_type_for, coverage
from datasites_core.validate import validate, validate_files


def test_outputs_are_deterministic(contract, raw):
    first = build_series_outputs(contract, transform(raw), contract.locations.names())
    second = build_series_outputs(contract, transform(raw).reverse(), contract.locations.names())  # row order must not matter
    assert first.keys() == second.keys()
    for path in first:
        assert first[path].body == second[path].body, path


def test_output_files(contract, raw):
    out = build_series_outputs(contract, transform(raw), contract.locations.names())
    assert sorted(out) == [
        "average/noaa-mlo.csv",
        "average/noaa-mlo.json",
        "average/world.csv",
        "average/world.json",
        "download/co2-monthly.csv",
        "download/co2-monthly.parquet",
        "trend/noaa-mlo.csv",
        "trend/noaa-mlo.json",
        "trend/world.csv",
        "trend/world.json",
    ]

    doc = json.loads(out["average/noaa-mlo.json"].body)
    assert doc["meta"]["units"] == {"value": "ppm", "uncertainty": "ppm"}
    assert doc["meta"]["license"] == "LicenseRef-US-Government-Work"
    assert doc["data"][0] == {"date": "1958-03", "value": 315.71, "uncertainty": None, "interpolated": None}
    assert doc["data"][-1]["date"] == "2026-09"

    csv_lines = out["average/noaa-mlo.csv"].body.decode().splitlines()
    assert csv_lines[0] == "date,value,uncertainty,interpolated"
    assert csv_lines[1] == "1958-03,315.71,,"
    assert "1975-12,330.77,,true" in csv_lines
    assert csv_lines[-1] == "2026-09,426.07,0.23,false"

    bulk = pl.read_parquet(io.BytesIO(out["download/co2-monthly.parquet"].body))
    assert bulk.columns == contract.columns
    assert len(bulk) == out["download/co2-monthly.csv"].rows == 32


def test_valid_table_passes(contract, raw):
    table = transform(raw)
    report = validate(contract, table, previous=table)
    assert report.status == "pass", report.errors + report.warnings


def test_out_of_range_value_blocks(contract, raw):
    table = transform(raw).with_columns(
        pl.when(pl.col("date") == "2026-09").then(4260.7).otherwise(pl.col("value")).alias("value")
    )
    report = validate(contract, table, previous=None)
    assert report.blocking
    assert any("outside [250.0, 600.0]" in e for e in report.errors)


def test_missing_values_block(contract, raw):
    table = transform(raw).with_columns(
        pl.when(pl.col("date") == "1979-01").then(None).otherwise(pl.col("value")).alias("value")
    )
    assert any("value:" in e and "null" in e for e in validate(contract, table, previous=None).errors)


def test_shrinking_table_blocks(contract, raw):
    full = transform(raw)
    report = validate(contract, full.head(10), previous=full)
    assert any("row count fell" in e for e in report.errors)
    assert any("newest date went from" in e for e in report.errors)


def test_unknown_location_and_duplicates_block(contract, raw):
    table = transform(raw)
    stray = table.head(1).with_columns(pl.lit("mars").alias("location"))
    report = validate(contract, pl.concat([table, stray, table.head(1)]), previous=None)
    assert any("locations not allowed" in e for e in report.errors)
    assert any("share a series/location/date key" in e for e in report.errors)


def test_bad_month_format_blocks(contract, raw):
    table = transform(raw).with_columns(pl.col("date").str.replace("-", "/"))
    assert any("not month" in e for e in validate(contract, table, previous=None).errors)


def test_large_revisions_only_warn(contract, raw):
    table = transform(raw)
    revised = table.with_columns((pl.col("value") + 1.0).alias("value"))
    report = validate(contract, revised, previous=table)
    assert not report.blocking
    assert any("revised by more than" in w for w in report.warnings)


def test_an_empty_or_misshapen_table_blocks(contract, raw):
    table = transform(raw)
    assert (
        "the table is empty" in validate(contract, table.clear(), previous=None).errors
    )
    [error] = validate(contract, table.drop("value"), previous=None).errors
    assert error.startswith("columns are ")


def test_series_that_moved_back_or_disappeared_are_named_up_to_ten(contract, raw):
    names = [f"s{i:02d}" for i in range(12)]
    wide = replace(contract, series={n: n for n in names})
    one = transform(raw).filter(
        (pl.col("series") == "average") & (pl.col("location") == "world")
    )
    before = pl.concat([one.with_columns(pl.lit(n).alias("series")) for n in names])
    after = before.filter(pl.col("date") < before["date"].max())
    errors = [
        e for e in validate(wide, after, previous=before).errors if "newest date" in e
    ]
    assert (
        len(errors) == 11
        and errors[-1]
        == "... and 2 more series/locations whose newest date went backwards"
    )
    report = validate(
        contract,
        transform(raw).filter(pl.col("location") == "world"),
        previous=transform(raw),
    )
    assert any(
        "1 locations disappeared (e.g. ['noaa-mlo'])" in w for w in report.warnings
    )


TABLE = Contract(
    site="s", id="d", version=1, title="T", description="d", pipeline="p", check_every="P1D", cadence="P1D", sla="P2D",
    source=Source("s", "S", "https://x", "CC0-1.0", True, "a"),
    schema=[Column("k", "str"), Column("n", "int", nullable=True), Column("x", "float", nullable=True), Column("ok", "bool", nullable=True)],
    checks=Checks(min_rows=2, ranges={"x": (0, 10)}, max_null_fraction={"n": 0.5}), kind="table", key=("k",), partition="k",
)  # fmt: skip


def rows(**columns):
    return pl.DataFrame(
        {
            "k": ["a", "b"],
            "n": [1, 2],
            "x": [1.0, float("nan")],
            "ok": [True, None],
            **columns,
        }
    )


@pytest.mark.parametrize(
    "columns, error",
    [
        ({"n": [1.5, 2.0]}, "n: dtype Float64, expected int"),
        ({"ok": ["y", "n"]}, "ok: dtype String, expected bool"),
        ({"k": [1, 2]}, "k: dtype Int64, expected str"),
        ({"k": ["a", "a"]}, "2 rows share a key (k)"),
        ({"k": ["a", None]}, "1 null values in key columns"),
        ({"k": ["a", None]}, "partition column k has null values"),
        ({"k": ["a", None]}, "k: 1 null values in a non-nullable column"),
        ({"x": [1.0, 11.0]}, "x: 1 values outside [0, 10] (e.g. 11.0)"),
        ({"n": pl.Series([None, None], dtype=pl.Int64)}, "n: 100.0% null, limit 50.0%"),
    ],
)
def test_table_mistakes_block(columns, error):
    assert (
        validate(TABLE, rows(), previous=None).errors == []
    )  # NaN is not out of range
    assert error in validate(TABLE, rows(**columns), previous=None).errors


def test_a_table_needs_its_minimum_rows_and_columns():
    assert validate(TABLE, rows().head(1), previous=None).errors == [
        "1 rows, the contract requires at least 2"
    ]
    assert validate(TABLE, rows().drop("n"), previous=None).blocking


def test_file_datasets_need_their_files_and_rows():
    files = replace(
        TABLE,
        kind="files",
        checks=Checks(min_rows=5, required_files=("a.json", "b.json")),
    )
    assert validate_files(files, {"a.json", "b.json"}, {"rows": 5}).status == "pass"
    assert validate_files(files, {"a.json"}, {}).errors == [
        "required files missing: ['b.json']", "0 features/rows, the contract requires at least 5",
    ]  # fmt: skip


def test_coverage_and_content_types_have_a_fallback():
    assert coverage(TABLE, rows()) == {"start": None, "end": None}
    dated = replace(TABLE, schema=[Column("day", "date", nullable=True)])
    assert coverage(
        dated, pl.DataFrame({"day": [None, "2026-02-01", "2026-01-01"]})
    ) == {"start": "2026-01-01", "end": "2026-02-01"}
    assert coverage(dated, pl.DataFrame({"day": [None]}, schema={"day": pl.Utf8})) == {
        "start": None,
        "end": None,
    }
    assert content_type_for("a.unknown") == "application/octet-stream"
