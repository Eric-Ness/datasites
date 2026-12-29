"""The GCAT reader: files that changed shape stop the run, and org codes get names only when every part is known."""

import polars as pl
import pytest

from datasites_satellite import gcat, gcat_catalog, gcat_launches
from satellite_helpers import gcat_raw


def test_updated_at_needs_the_updated_line():
    assert gcat.updated_at(b"#A\tB\n1\t2\n") is None


def test_a_stray_windows_1252_byte_does_not_stop_the_catalog():
    assert gcat.read_tsv(b"#A\tB\nCaf\xe9\t2\n")["A"].to_list() == ["Café"]


def test_files_without_a_usable_header_are_refused():
    with pytest.raises(ValueError, match="orgs: no '#'-prefixed column header line"):
        gcat.read_tsv(b"A\tB\n1\t2\n", "orgs")
    with pytest.raises(ValueError, match="duplicate column names"):
        gcat.read_tsv(b"#A\tA\n1\t2\n")


def test_lookup_calls_the_function_once_per_value_and_keeps_nulls():
    calls = []

    def upper(value):
        calls.append(value)
        return value.upper()

    df = pl.DataFrame(
        {"a": ["x", "y", "x", None], "none": pl.Series([None] * 4, dtype=pl.Utf8)}
    )
    out = df.select(gcat.lookup(pl.col("a"), upper), gcat.lookup(pl.col("none"), upper))
    assert (
        out["a"].to_list() == ["X", "Y", "X", None]
        and out["none"].to_list() == [None] * 4
    )
    assert sorted(calls) == ["x", "y"]


@pytest.mark.parametrize(
    "code, name",
    [
        (None, None),
        ("CIA", "Agency"),
        ("CIA?", "Agency"),
        ("SF/CIA", "Space Force / Agency"),
        ("SF/XX", None),
        ("XX", None),
    ],
)
def test_org_names(code, name):
    assert gcat.org_name(code, {"CIA": "Agency", "SF": "Space Force"}) == name


def test_launch_dates_say_how_precise_they_are():
    assert (
        gcat_launches._date("1957 Oct  4 1928:34"),
        gcat_launches._time("1957 Oct  4 1928:34"),
    ) == ("1957-10-04", "1957-10-04T19:28:34Z")
    assert (gcat_launches._date("1957 Oct"), gcat_launches._time("1957 Oct")) == (
        None,
        None,
    )
    assert [gcat_launches._precision(t) for t in ("1957 Oct", "1957 Oct?", "2027 Octs", "-")] == [
        "month", "month (uncertain)", "month (scheduled)", None,
    ]  # fmt: skip
    assert (gcat_launches._date("-"), gcat_launches._time("-")) == (None, None)


def swap_first(raw: dict, name: str, column: str, value: str) -> dict:
    """The raw files with one column of the first record replaced."""
    lines = raw[name].decode().split("\n")
    at = next(
        i for i, line in enumerate(lines) if line.startswith("#") and "\t" in line
    )
    header = [h.strip() for h in lines[at].lstrip("#").split("\t")]
    row = next(
        i
        for i in range(at + 1, len(lines))
        if lines[i].strip() and not lines[i].startswith("#")
    )
    cells = lines[row].split("\t")
    cells[header.index(column)] = value
    lines[row] = "\t".join(cells)
    return raw | {name: "\n".join(lines).encode()}


def test_an_undocumented_launch_code_stops_the_run():
    with pytest.raises(ValueError, match="undocumented LaunchCode 'OS123'"):
        gcat_launches.transform(
            swap_first(gcat_raw(gcat_launches), "launch", "LaunchCode", "OS123")
        )


def test_catalog_records_that_break_the_documented_rules_stop_the_run():
    raw = gcat_raw(gcat_catalog)
    with pytest.raises(ValueError, match="does not carry the S prefix"):
        gcat_catalog.transform(swap_first(raw, "satcat", "JCAT", "Q00001"))
    with pytest.raises(ValueError, match="SatType byte 1"):
        gcat_catalog.transform(swap_first(raw, "satcat", "Type", "Q"))
