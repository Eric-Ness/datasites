"""The checks every state's results go through, whatever the adapter: each one stops a wrong number being published."""

from __future__ import annotations

import polars as pl
import pytest

from datasites_election.adapters import base
from datasites_election.adapters.wa import Washington

ROW = {
    "resource": "AllCounties", "county_fips": "53001", "county_name": "Adams", "office": "US SENATE", "district": "STATEWIDE",
    "candidate": "A", "party_detailed": "DEMOCRAT", "writein": False, "mode": "TOTAL", "candidatevotes": 5,
}  # fmt: skip


def finish(*rows, schema=base.PARSED_COLUMNS):
    class Fixed(Washington):
        def parse(self, raw):
            return pl.DataFrame(
                [{**ROW, **row} for row in rows], schema=schema, orient="row"
            )

    return base.to_county_rows(Fixed(), {}, 2024, stage="GEN", special=set())


@pytest.mark.parametrize(
    "rows, message",
    [
        ([], "no federal or statewide contests found"),
        ([{"candidate": None}], "null candidate values"),
        ([{"mode": "FAX"}], r"unknown vote modes \['FAX'\]"),
        ([{"district": "8"}], r"bad district values \['8'\]"),
        ([{"county_fips": "53999"}], r"not in the registry for WA: \['53999'\]"),
        ([{}, {}], "2 rows repeat a county/contest/ballot line/mode"),
        (
            [{}, {"candidate": "B", "mode": "ELECTION DAY"}],
            "vote-mode rows without a TOTAL row",
        ),
    ],
)
def test_wrong_rows_stop_the_run(rows, message, monkeypatch):
    monkeypatch.setattr(
        Washington, "reports_by_county", False
    )  # one county is enough for these checks
    with pytest.raises(ValueError, match=message):
        finish(*rows)


def test_an_adapter_with_other_columns_is_a_bug():
    with pytest.raises(TypeError, match="parse\\(\\) returned"):
        finish({}, schema={**base.PARSED_COLUMNS, "candidatevotes": pl.Float64})


def test_text_helpers():
    assert (
        base.decode("\ufeffPeña".encode())
        == "Peña"
        == base.decode("Peña".encode("cp1252"))
    )
    assert base.whole_votes(pl.Series([" 1,204 "]), "x").to_list() == [1204]
    with pytest.raises(
        ValueError, match="x: vote counts that are not whole numbers: \\['1.5'\\]"
    ):
        base.whole_votes(pl.Series(["1.5"]), "x")
    assert (base.office_number("#02"), base.office_number("07")) == (2, 7)
    with pytest.raises(ValueError, match="not a district or position number"):
        base.office_number("At large")
