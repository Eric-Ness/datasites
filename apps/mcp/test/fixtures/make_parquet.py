"""Writes the Parquet fixtures for apps/mcp's tests with the pipeline's own output code, so the tests read exactly
what a publish writes. Run from the repo root after changing the table layout in datasites_core/outputs.py:

    uv run --project pipelines python apps/mcp/test/fixtures/make_parquet.py

types.parquet          a table with every column type, written as a publish writes it (partition-first), in
                       row groups of 100 rows so a partition spans several
types-keyorder.parquet the same rows in key order, as tables published before the partition-first layout are
types.json             the table/<partition>.json rows of every partition, and "all": what query_table must match
ejscreen.parquet       EJScreen-shaped rows (the real contract's columns) for the end-to-end tool test
ejscreen-CA.json       that file's CA partition rows
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from datasites_core import outputs
from datasites_core.contracts import load_contract, parse_contract

HERE = Path(__file__).parent
SOURCE = {"id": "test", "name": "Test", "url": "https://example.org/", "license": "CC0-1.0", "commercial_ok": True, "attribution": "Test"}
GROUP_ROWS = 100


def types_table() -> pl.DataFrame:
    rng = random.Random(7)
    n = 1_200
    groups = ["alpha", "beta", "gamma", None]
    rows = []
    for i in range(n):
        g = groups[0] if i % 7 < 3 else groups[1] if i % 7 < 5 else groups[2] if i % 7 < 6 else groups[3]
        rows.append(
            {
                "id": f"r{i:05d}",
                "group": g,
                "count": rng.randrange(-5, 10_000_000_000) if i % 11 else None,  # past 32 bits: INT64
                "score": float("nan") if i % 13 == 0 else None if i % 17 == 0 else round(rng.uniform(-100, 100), 3),
                "flag": None if i % 19 == 0 else rng.random() < 0.4,
                "day": None if i % 23 == 0 else date(1990, 1, 1) + timedelta(days=rng.randrange(0, 13_000)),
                "year": 1990 + rng.randrange(0, 36),
                "stamp": None if i % 29 == 0 else f"2026-0{1 + i % 9}-1{i % 10}T0{i % 10}:30:00Z",
                "label": rng.choice(["North", "south", "Éast", "west side", "", None]),
            }
        )
    return pl.DataFrame(rows).with_columns(pl.col("year").cast(pl.Int32), pl.col("count").cast(pl.Int64))


def types_contract():
    return parse_contract(
        "testsite",
        {
            "id": "types",
            "pipeline": "fixture",
            "version": 1,
            "kind": "table",
            "title": "Types",
            "description": "Every column type",
            "check_every": "P1D",
            "cadence": "P1D",
            "sla": "P7D",
            "source": SOURCE,
            "key": ["id"],
            "partition": "group",
            "schema": [
                {"name": "id", "type": "str"},
                {"name": "group", "type": "str", "nullable": True},
                {"name": "count", "type": "int", "nullable": True},
                {"name": "score", "type": "float", "nullable": True, "unit": "points"},
                {"name": "flag", "type": "bool", "nullable": True},
                {"name": "day", "type": "date", "nullable": True},
                {"name": "year", "type": "year"},
                {"name": "stamp", "type": "datetime", "nullable": True},
                {"name": "label", "type": "str", "nullable": True},
            ],
        },
        "fixture",
    )


def ejscreen_table(columns: list[str]) -> pl.DataFrame:
    rng = random.Random(11)
    rows = []
    for state, fips, count in (("CA", "06", 400), ("DE", "10", 60), ("TX", "48", 140)):
        for i in range(count):
            row: dict[str, object] = {c: round(rng.uniform(0, 100), 4) if i % 9 else None for c in columns}
            row.update(block_group=f"{fips}{i:010d}", edition=2015 + i % 10, state=state, population=rng.randrange(0, 5_000))
            rows.append(row)
    return pl.DataFrame(rows).select(columns).with_columns(pl.col("edition").cast(pl.Int64), pl.col("population").cast(pl.Int64))


def main(out: Path = HERE) -> str:
    saved = outputs.TABLE_PARQUET_ROW_GROUP
    outputs.TABLE_PARQUET_ROW_GROUP = GROUP_ROWS
    try:
        contract = types_contract()
        table = types_table()
        files = outputs.build_table_outputs(contract, table)
        (out / "types.parquet").write_bytes(files["download/types.parquet"].body)
        (out / "types-keyorder.parquet").write_bytes(outputs._parquet(outputs.sort_table(contract, table), GROUP_ROWS))
        partitions = {
            path[len("table/") : -len(".json")]: json.loads(f.body)["rows"]
            for path, f in files.items()
            if path.startswith("table/") and path.endswith(".json")
        }
        (out / "types.json").write_text(json.dumps(partitions, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        ej = load_contract("pollutiondata/ejscreen-block-groups")
        ej_files = outputs.build_table_outputs(ej, ejscreen_table([c.name for c in ej.schema]))
        (out / "ejscreen.parquet").write_bytes(ej_files["download/ejscreen-block-groups.parquet"].body)
        ca = json.loads(ej_files["table/CA.json"].body)["rows"]
        (out / "ejscreen-CA.json").write_text(json.dumps(ca, separators=(",", ":")), encoding="utf-8")
    finally:
        outputs.TABLE_PARQUET_ROW_GROUP = saved
    return f"wrote {len(partitions)} partitions of types ({len(table)} rows) and {len(ca)} EJScreen CA rows"


if __name__ == "__main__":
    print(main())
