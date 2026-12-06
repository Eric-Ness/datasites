"""Turns a pipeline's table into the published files. Output is deterministic: same table, same bytes.

series  <series>/<location>.json|csv per place, plus download/<id>.csv|parquet
table   table/<partition>.json|csv per partition (and table/all.* when small), plus download/<id>.csv|parquet
files   whatever the pipeline built (see publish.py)
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import polars as pl

from .contracts import Contract

JSON_TYPE = "application/json"
CSV_TYPE = "text/csv; charset=utf-8"
PARQUET_TYPE = "application/vnd.apache.parquet"
TABLE_ALL_MAX_ROWS = 50_000  # above this, table/all.* is skipped and clients use download/ or partitions
# A table's Parquet download is written partition by partition in row groups of at most this many rows, so a reader
# (the MCP server's query_table) can fetch one partition's row groups by range without reading the rest.
TABLE_PARQUET_ROW_GROUP = 50_000

CONTENT_TYPES = {
    ".json": JSON_TYPE,
    ".geojson": "application/geo+json",
    ".topojson": JSON_TYPE,
    ".csv": CSV_TYPE,
    ".parquet": PARQUET_TYPE,
    ".pmtiles": "application/vnd.pmtiles",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
}


@dataclass(frozen=True)
class Output:
    body: bytes
    content_type: str
    rows: int


@dataclass(frozen=True)
class Kept:
    """In build()'s result, a file carried over unchanged from the published version: its entry from
    ctx.previous_files(). Nothing is read or uploaded, so an archive of thousands of files grows cheaply."""

    entry: dict[str, Any]


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False, sort_keys=True)


def _json_rows(df: pl.DataFrame) -> str:
    """Row-oriented JSON array; NaN becomes null."""
    floats = [c for c, t in df.schema.items() if t in (pl.Float32, pl.Float64)]
    if floats:
        df = df.with_columns(pl.col(floats).fill_nan(None))
    return df.write_json() if len(df) else "[]"


def _csv(df: pl.DataFrame) -> bytes:
    return df.write_csv(line_terminator="\n").encode()


def _parquet(df: pl.DataFrame, row_group_size: int | None = None) -> bytes:
    buf = io.BytesIO()
    df.write_parquet(buf, compression="zstd", statistics=True, row_group_size=row_group_size)
    return buf.getvalue()


def _source_meta(contract: Contract) -> dict:
    return {
        "dataset": contract.id,
        "source": contract.source.name,
        "license": contract.source.license,
        "attribution": contract.source.attribution,
    }


def sort_table(contract: Contract, table: pl.DataFrame) -> pl.DataFrame:
    if contract.kind == "series":
        return table.select(contract.columns).sort(["series", "location", "date"])
    return table.select(contract.columns).sort(list(contract.key))


def build_series_outputs(contract: Contract, table: pl.DataFrame, location_names: dict[str, str]) -> dict[str, Output]:
    return dict(iter_series_outputs(contract, table, location_names))


def iter_series_outputs(contract: Contract, table: pl.DataFrame, location_names: dict[str, str]) -> Iterator[tuple[str, Output]]:
    """Yields files one at a time, so a county-scale dataset never holds all its outputs in memory."""
    table = sort_table(contract, table)
    value_columns = [c.name for c in contract.schema]
    units = {c.name: c.unit for c in contract.schema if c.unit}
    # series_units overrides every unit-bearing column for its series (degF for tavg, in for pcpn).
    units_for = {
        s: {name: contract.series_units.get(s, unit) for name, unit in units.items()} for s in contract.series
    }
    # The table is sorted by series and location, so each group is a contiguous zero-copy slice.
    bounds = (
        table.select("series", "location")
        .with_row_index("_row")
        .group_by(["series", "location"], maintain_order=True)
        .agg(pl.col("_row").first().alias("start"), pl.len().alias("rows"))
    )
    for series, location, start, rows in bounds.iter_rows():
        values = table.slice(start, rows).select(value_columns)
        meta = {
            **_source_meta(contract),
            "series": series,
            "series_name": contract.series[series],
            "location": location,
            "location_name": location_names.get(location, location),
            "units": units_for.get(series, units),
        }
        body = '{"meta":' + _dumps(meta) + ',"data":' + _json_rows(values) + "}"
        yield f"{series}/{location}.json", Output(body.encode(), JSON_TYPE, rows)
        yield f"{series}/{location}.csv", Output(_csv(values), CSV_TYPE, rows)
    yield f"download/{contract.id}.csv", Output(_csv(table), CSV_TYPE, len(table))
    yield f"download/{contract.id}.parquet", Output(_parquet(table), PARQUET_TYPE, len(table))


def iter_table_outputs(contract: Contract, table: pl.DataFrame) -> Iterator[tuple[str, Output]]:
    """The table's files one at a time, so a big table (water-quality-measures: 21 million rows) never has every
    partition's JSON and CSV in memory at once."""
    table = sort_table(contract, table)
    units = {c.name: c.unit for c in contract.schema if c.unit}
    meta = {**_source_meta(contract), "key": list(contract.key), "units": units}

    def files(name: str, rows: pl.DataFrame, extra: dict) -> Iterator[tuple[str, Output]]:
        body = '{"meta":' + _dumps({**meta, **extra, "rows": len(rows)}) + ',"rows":' + _json_rows(rows) + "}"
        yield f"table/{name}.json", Output(body.encode(), JSON_TYPE, len(rows))
        yield f"table/{name}.csv", Output(_csv(rows), CSV_TYPE, len(rows))

    if contract.partition:
        # one partition's rows at a time, by index: partition_by would copy the whole table at once
        groups = table.select(contract.partition).with_row_index("_row").group_by(contract.partition, maintain_order=True).agg("_row")
        for value, rows in groups.iter_rows():
            yield from files(str(value), table[rows], {"partition": {contract.partition: value}})
    if len(table) <= TABLE_ALL_MAX_ROWS:
        yield from files("all", table, {})
    yield f"download/{contract.id}.csv", Output(_csv(table), CSV_TYPE, len(table))
    # Partition-first, keeping key order inside each partition: every partition is one run of rows, in the order of
    # its table/<partition> files.
    bulk = table.sort(contract.partition, maintain_order=True) if contract.partition else table
    yield f"download/{contract.id}.parquet", Output(_parquet(bulk, TABLE_PARQUET_ROW_GROUP), PARQUET_TYPE, len(table))


def build_table_outputs(contract: Contract, table: pl.DataFrame) -> dict[str, Output]:
    return dict(iter_table_outputs(contract, table))


def content_type_for(path: str) -> str:
    for ext, ctype in CONTENT_TYPES.items():
        if path.endswith(ext):
            return ctype
    return "application/octet-stream"


def coverage(contract: Contract, table: pl.DataFrame | None) -> dict[str, str | None]:
    column = contract.time_column
    if table is None or table.is_empty() or column is None or column not in table.columns:
        return {"start": None, "end": None}
    values = table[column].drop_nulls().cast(pl.Utf8)
    if values.is_empty():
        return {"start": None, "end": None}
    return {"start": values.min(), "end": values.max()}
