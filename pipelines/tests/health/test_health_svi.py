import pytest

from datasites_core.contracts import load_contract
from datasites_core.validate import validate
from datasites_health import svi, svi_county, svi_tract


@pytest.fixture(autouse=True)
def small(monkeypatch):
    monkeypatch.setattr(svi, "YEARS", [2000, 2010, 2022])
    monkeypatch.setattr(svi, "MIN_ROWS", {"tract": 1, "county": 1, "puerto-rico": 1})


def csv(header, *rows):
    return ("\n".join(",".join(r) for r in [header, *rows]) + "\n").encode()


T2000 = [
    "STATE_FIPS",
    "CNTY_FIPS",
    "STCOFIPS",
    "FIPS",
    "STATE_ABBR",
    "COUNTY",
    "USTP",
    "USG1TP",
    "USG2TP",
    "USG3TP",
    "USG4TP",
    "Totpop2000",
]
ALIAS = [
    "ST",
    "COU",
    "STCNTY",
    "FIPS",
    "ST_ABBR",
    "COUNTY",
    "RPL_THEMES",
    "RPL_THEME1",
    "RPL_THEME2",
    "RPL_THEME3",
    "RPL_THEME4",
    "TOTPOP",
]
T2010 = [
    "FIPS",
    "STATE_ABBR",
    "COUNTY",
    "E_TOTPOP",
    "R_PL_THEMES",
    "R_PL_THEME1",
    "R_PL_THEME2",
    "R_PL_THEME3",
    "R_PL_THEME4",
]
C2010 = [
    "ST",
    "FIPS",
    "E_TOTPOP",
    "R_PL_THEMES",
    "R_PL_THEME1",
    "R_PL_THEME2",
    "R_PL_THEME3",
    "R_PL_THEME4",
]
T2022 = [
    "FIPS",
    "ST_ABBR",
    "COUNTY",
    "E_TOTPOP",
    "RPL_THEMES",
    "RPL_THEME1",
    "RPL_THEME2",
    "RPL_THEME3",
    "RPL_THEME4",
]
C2022 = [
    "FIPS",
    "E_TOTPOP",
    "RPL_THEMES",
    "RPL_THEME1",
    "RPL_THEME2",
    "RPL_THEME3",
    "RPL_THEME4",
]


def raw(
    tract_2022=(
        "01001020100",
        "AL",
        "Autauga County",
        "1912",
        "0.315",
        "0.1",
        "0.2",
        "0.3",
        "0.4",
    ),
):
    return {
        "tract-2000": csv(
            T2000,
            ALIAS,
            [
                "01",
                "001",
                "01001",
                "01001020100",
                "AL",
                "Autauga",
                "0.46",
                "0.5",
                "0.6",
                "0",
                "0.5",
                "1879",
            ],
        ),
        "county-2000": csv(
            T2000,
            ALIAS,
            [
                "01",
                "001",
                "01001",
                "",
                "AL",
                "Autauga",
                "0.3",
                "0.3",
                "0.3",
                "0.3",
                "0.3",
                "43671",
            ],
        ),
        "tract-2010": csv(
            T2010,
            [
                "1001020100",
                "AL",
                "Autauga County",
                "1809.0",
                "-999",
                "-999",
                "-999",
                "-999",
                "-999",
            ],
        ),
        "county-2010": csv(
            C2010, ["AL", "1001", "53155", "0.3512", "0.4", "0.5", "0.6", "0.7"]
        ),
        "tract-2022": csv(T2022, tract_2022),
        "county-2022": csv(
            C2022, ["01001", "58761", "0.25", "0.1", "0.2", "0.3", "0.4"]
        ),
        "puerto-rico-2022": csv(
            T2022,
            [
                "72001956300",
                "PR",
                "Adjuntas Municipio",
                "2000",
                "0.9",
                "0.9",
                "0.9",
                "0.9",
                "0.9",
            ],
        ),
    }


def test_every_edition_reads_as_published():
    tracts, counties = svi_tract.transform(raw()), svi_county.transform(raw())
    for ref, table in (
        ("healthdata/svi-tract", tracts),
        ("healthdata/svi-county", counties),
    ):
        contract = load_contract(ref)
        assert table.columns == contract.columns
        assert [
            e
            for e in validate(contract, table, None).errors
            if "rows, the contract requires" not in e and "% null, limit" not in e
        ] == []
    rows = {(r["edition"], r["tract"]): r for r in tracts.rows(named=True)}
    assert (
        rows[2000, "01001020100"]["overall"] == 0.46
        and rows[2000, "01001020100"]["population"] == 1879
    )
    assert (
        rows[2010, "01001020100"]["overall"] is None
        and rows[2010, "01001020100"]["population"] == 1809
    )
    assert rows[2022, "72001956300"]["ranked_within"] == "Puerto Rico"
    assert (
        rows[2022, "01001020100"]["ranked_within"] == "United States"
        and rows[2022, "01001020100"]["minority"] == 0.3
    )
    assert counties.sort("date").select("location", "date", "overall").rows() == [
        ("us-county-01001", "2000", 0.3), ("us-county-01001", "2010", 0.3512), ("us-county-01001", "2022", 0.25),
    ]  # fmt: skip


def test_a_rank_outside_zero_to_one_stops_the_run():
    with pytest.raises(ValueError, match="outside 0-1"):
        svi_tract.transform(
            raw(("01001020100", "AL", "X", "1", "1.5", "0", "0", "0", "0"))
        )


def test_a_bad_tract_code_stops_the_run():
    with pytest.raises(ValueError, match="11-digit"):
        svi_tract.transform(
            raw(("1001020100100", "AL", "X", "1", "0.5", "0", "0", "0", "0"))
        )


def test_a_missing_rank_column_stops_the_run():
    bad = raw()
    bad["county-2022"] = csv(
        C2022[:-1], ["01001", "58761", "0.25", "0.1", "0.2", "0.3"]
    )
    with pytest.raises(ValueError, match="missing"):
        svi_county.transform(bad)
