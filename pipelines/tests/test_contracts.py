"""Contract files: every mistake is refused with a message that says what is wrong."""

import copy

import pytest

from datasites_core import contracts as c

SERIES = {
    "id": "d", "version": 1, "title": "T", "description": "a\n  b", "pipeline": "p", "check_every": "P1D", "cadence": "P1D", "sla": "P2D",
    "source": {"id": "s", "name": "S", "url": "https://x", "license": "CC0-1.0", "commercial_ok": None, "attribution": "a"},
    "schema": [{"name": "date", "type": "month"}, {"name": "value", "type": "float", "unit": "ppm"}],
    "series": {"t": "T"}, "locations": {"world": "World"},
}  # fmt: skip
TABLE = {
    **{k: v for k, v in SERIES.items() if k not in ("series", "locations")},
    "kind": "table",
    "key": ["date"],
}


def parse(base, **changes):
    data = copy.deepcopy(base)
    for key, value in changes.items():
        data[key] = value
    return c.parse_contract("site", data, "f.yaml")


def test_a_good_contract_is_tidied_and_given_its_defaults():
    series = parse(SERIES)
    assert (series.ref, series.description, series.kind, series.scheduled) == (
        "site/d",
        "a b",
        "series",
        True,
    )
    assert (
        series.columns == ["series", "location", "date", "value"]
        and series.time_column == "date"
    )
    assert series.checks.newest_not_older is True
    table = parse(TABLE)
    assert table.columns == ["date", "value"] and table.checks.newest_not_older is False
    assert (
        parse(TABLE, schema=[{"name": "k", "type": "str"}], key=["k"]).time_column
        is None
    )


@pytest.mark.parametrize(
    "base, changes, message",
    [
        (SERIES, {"kind": "graph"}, "kind must be one of"),
        (SERIES, {"title": ""}, "missing required field 'title'"),
        (SERIES, {"source": {"id": "s"}}, "source.commercial_ok is required"),
        (SERIES, {"schema": [{"name": "date", "type": "when"}]}, "column 'date' has unknown type 'when'"),
        (SERIES, {"schema": [{"name": "date", "type": "month"}] * 2}, "duplicate schema column names"),
        (SERIES, {"series_units": {"x": "in"}}, r"series_units names series not in 'series': \['x'\]"),
        (SERIES, {"schema": [{"name": "date", "type": "month"}], "series_units": {"t": "in"}}, "at least one schema column with a unit"),
        (SERIES, {"schema": [{"name": "value", "type": "float"}]}, "first schema column of a series dataset must be 'date'"),
        (SERIES, {"series": {}}, "needs a 'series' map"),
        (SERIES, {"locations": None}, "needs 'locations'"),
        (SERIES, {"locations": ["world"]}, "locations must be a mapping"),
        (SERIES, {"locations": {"registry": "us-city"}}, r"unknown registry level\(s\) \['us-city'\]"),
        (SERIES, {"locations": {"pattern": "("}}, "invalid locations.pattern"),
        (SERIES, {"schema": [*SERIES["schema"], {"name": "location", "type": "str"}]}, "are reserved column names"),
        (TABLE, {"schema": []}, "a table dataset needs a schema"),
        (TABLE, {"key": []}, "a table dataset needs a 'key'"),
        (TABLE, {"partition": "state"}, r"key/partition columns not in schema: \['state'\]"),
        (TABLE, {"checks": {"ranges": {"x": [0, 1]}}}, "check refers to unknown column 'x'"),
        (TABLE, {"checks": {"row_drop_is_miss": True}}, "needs checks.rows_min_ratio"),
        (TABLE, {"kind": "files"}, "a files dataset needs checks.required_files"),
    ],
)  # fmt: skip
def test_mistakes_are_refused(base, changes, message):
    with pytest.raises(c.ContractError, match=message) as err:
        parse(base, **changes)
    assert str(err.value).startswith("f.yaml: ")


def test_locations_come_from_a_map_a_level_or_a_pattern():
    some = parse(
        SERIES,
        locations={
            "registry": "us-state",
            "pattern": r"\d{8}",
            "explicit": {"dc-metro": "DC metro"},
        },
    ).locations
    names = some.names()
    assert (
        names["us-md"] == "Maryland"
        and names["dc-metro"] == "DC metro"
        and "usa" not in names
    )
    assert (
        some.allows("us-md")
        and some.allows("01646500")
        and not some.allows("0164650")
        and not some.allows("usa")
    )


def test_the_repo_is_found_from_the_environment_or_a_folder_above(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("DATASITES_ROOT", str(tmp_path))
    assert c.repo_root() == tmp_path
    monkeypatch.delenv("DATASITES_ROOT")
    inside = tmp_path / "a" / "b"
    inside.mkdir(parents=True)
    (tmp_path / "contracts" / "sites").mkdir(parents=True)
    monkeypatch.chdir(inside)
    assert c.repo_root() == tmp_path
    (tmp_path / "contracts" / "sites").rmdir()
    monkeypatch.setattr(c, "__file__", str(tmp_path / "x.py"))
    with pytest.raises(c.ContractError, match="cannot find the repo root"):
        c.repo_root()


def test_contract_files_are_found_by_site_and_must_match_their_name(tmp_path):
    import yaml

    folder = tmp_path / "contracts" / "sites" / "one" / "datasets"
    folder.mkdir(parents=True)
    (tmp_path / "contracts" / "sites" / "empty").mkdir()
    (folder / "d.yaml").write_text(yaml.safe_dump(SERIES), encoding="utf-8")
    assert [x.ref for x in c.all_contracts(tmp_path)] == ["one/d"]
    assert c.site_contracts("nope", tmp_path) == []
    with pytest.raises(c.ContractError, match="expected <site>/<dataset>, got 'one'"):
        c.load_contract("one", tmp_path)
    with pytest.raises(c.ContractError, match="no contract at"):
        c.load_contract("one/e", tmp_path)
    (folder / "e.yaml").write_text(yaml.safe_dump(SERIES), encoding="utf-8")
    with pytest.raises(c.ContractError, match="id 'd' must match the file name"):
        c.load_contract("one/e", tmp_path)
