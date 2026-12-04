import hashlib

import polars as pl
import pytest

from datasites_climate import billion_dollar_disasters as bdd
from datasites_core.contracts import load_contract
from datasites_core.validate import validate

OLD = (
    b"Weather and Climate Billion-Dollar Disasters (CPI-Adjusted)\r\n"
    b"Name,Disaster,Begin Date,End Date,Total CPI-Adjusted Cost (Millions of Dollars),Deaths\r\n"
    b'"Hurricane Sally, Gulf (September 2020)",Tropical Cyclone,20200915,20200917,TBD,5\r\n'
)
NEW = (
    b"Weather and Climate Billion-Dollar Disasters,,,,,,\r\nCost values are in millions of dollars,,,,,,\r\n"
    b"Name,Disaster,Begin Date,End Date,CPI-Adjusted Cost,Unadjusted Cost,Deaths\r\n"
    b"Hurricane Allen (August 1980),Tropical Cyclone,19800807,19800811,2236.2,590,13\r\n"
    b"Hurricane Milton (October 2024),Tropical Cyclone,20241009,20241010,TBD,TBD,24\r\n"
)


@pytest.fixture
def raw(monkeypatch):
    bodies = {"1.1": OLD, "website": NEW}
    pins = {
        r: (bdd.RELEASES[r][0], bdd.RELEASES[r][1], hashlib.sha256(b).hexdigest())
        for r, b in bodies.items()
    }
    monkeypatch.setattr(bdd, "RELEASES", pins)
    return bodies


def test_both_layouts_read_as_published(raw):
    table = bdd.transform(raw)
    contract = load_contract("climatedata/billion-dollar-disasters")
    assert table.columns == contract.columns
    assert [
        e
        for e in validate(contract, table, None).errors
        if "rows, the contract requires" not in e
    ] == []
    sally, allen, milton = table.rows(named=True)
    assert sally["name"] == "Hurricane Sally, Gulf (September 2020)"
    assert (sally["released"], sally["begin_date"], sally["deaths"]) == (
        "2020-03-11",
        "2020-09-15",
        5,
    )
    assert sally["cost_adjusted"] is None and sally["cost_unadjusted"] is None
    assert (allen["release"], allen["released"], allen["event"]) == ("website", None, 1)
    assert (allen["cost_adjusted"], allen["cost_unadjusted"]) == (2236.2, 590.0)
    assert milton["cost_unadjusted"] is None and milton["deaths"] == 24


def test_a_changed_final_file_stops_the_run(raw):
    raw["website"] = NEW.replace(b",13\r", b",14\r")
    with pytest.raises(ValueError, match="has changed"):
        bdd.transform(raw)


@pytest.mark.parametrize(
    "body, why",
    [
        (OLD.replace(b"Deaths", b"Fatalities"), "unexpected columns"),
        (OLD.replace(b"Name,", b"Title,"), "no header"),
        (OLD.replace(b",5\r", b"\r"), "has 5 fields"),
        (OLD.replace(b"20200915", b"9/15/2020"), "bad date"),
        (OLD.replace(b"TBD", b"unknown"), "could not convert"),
    ],
)
def test_layout_changes_are_errors_not_guesses(body, why):
    with pytest.raises(ValueError, match=why):
        bdd.read_release("1.1", body)


def test_22_pinned_releases_in_order():
    dates = [d for d, _, _ in bdd.RELEASES.values()]
    assert len(dates) == 22 and dates[-1] is None and dates[:-1] == sorted(dates[:-1])
    assert len({sha for _, _, sha in bdd.RELEASES.values()}) == 22
    assert (
        pl.DataFrame(schema=bdd.SCHEMA).columns
        == load_contract("climatedata/billion-dollar-disasters").columns
    )
