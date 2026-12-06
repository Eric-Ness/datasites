"""A table's Parquet download is written partition by partition, each partition in the order of its table/<partition>
files, so a reader can fetch one partition's row groups by range (the MCP server's query_table does). The row-group
size itself is checked by apps/mcp's tests, which read fixtures this code wrote (apps/mcp/test/fixtures)."""

import io
import json

import polars as pl

from datasites_core import outputs
from datasites_core.contracts import parse_contract

SOURCE = {"id": "t", "name": "T", "url": "https://example.org/", "license": "CC0-1.0", "commercial_ok": True, "attribution": "T"}


def table_contract(partition: str | None):
    return parse_contract(
        "testsite",
        {
            "id": "thing",
            "version": 1,
            "kind": "table",
            "pipeline": "fake",
            "title": "Thing",
            "description": "A test table",
            "check_every": "P1D",
            "cadence": "P1D",
            "sla": "P7D",
            "source": SOURCE,
            "key": ["id"],
            **({"partition": partition} if partition else {}),
            "schema": [
                {"name": "id", "type": "str"},
                {"name": "state", "type": "str", "nullable": True},
                {"name": "value", "type": "float", "nullable": True},
            ],
        },
        "test",
    )


ROWS = pl.DataFrame(
    {
        "id": ["e", "b", "a", "d", "c", "f", "g"],
        "state": ["TX", "CA", "TX", None, "CA", "AK", "CA"],
        "value": [5.0, 2.0, 1.0, 4.0, 3.0, None, 7.0],
    }
)


def test_parquet_is_partition_first_in_each_partitions_file_order():
    out = outputs.build_table_outputs(table_contract("state"), ROWS)
    bulk = pl.read_parquet(io.BytesIO(out["download/thing.parquet"].body))
    # Null first, then by value; inside a partition, key order.
    assert bulk["id"].to_list() == ["d", "f", "b", "c", "g", "a", "e"]
    for name in ("None", "AK", "CA", "TX"):
        rows = json.loads(out[f"table/{name}.json"].body)["rows"]
        part = bulk.filter(pl.col("state").is_null() if name == "None" else pl.col("state") == name)
        assert part.to_dicts() == rows, name
    # The CSV download and the all partition keep key order.
    assert out["download/thing.csv"].body.decode().splitlines()[1].startswith("a,")
    assert [r["id"] for r in json.loads(out["table/all.json"].body)["rows"]] == ["a", "b", "c", "d", "e", "f", "g"]


def test_parquet_without_a_partition_stays_in_key_order():
    out = outputs.build_table_outputs(table_contract(None), ROWS)
    bulk = pl.read_parquet(io.BytesIO(out["download/thing.parquet"].body))
    assert bulk["id"].to_list() == ["a", "b", "c", "d", "e", "f", "g"]


def test_parquet_layout_is_deterministic():
    a = outputs.build_table_outputs(table_contract("state"), ROWS)["download/thing.parquet"].body
    b = outputs.build_table_outputs(table_contract("state"), ROWS.reverse())["download/thing.parquet"].body
    assert a == b


FIXTURES = ["types.parquet", "types-keyorder.parquet", "types.json", "ejscreen.parquet", "ejscreen-CA.json"]


def test_mcp_parquet_fixtures_are_what_the_pipeline_writes(tmp_path):
    """apps/mcp's tests read Parquet files this code wrote; a layout change must regenerate them (the script says how)."""
    import importlib.util
    from pathlib import Path

    here = Path(__file__).resolve().parents[2] / "apps" / "mcp" / "test" / "fixtures"
    spec = importlib.util.spec_from_file_location("make_parquet", here / "make_parquet.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.main(tmp_path)
    for name in FIXTURES:
        assert (tmp_path / name).read_bytes() == (here / name).read_bytes(), f"{name} is stale: run apps/mcp/test/fixtures/make_parquet.py"
