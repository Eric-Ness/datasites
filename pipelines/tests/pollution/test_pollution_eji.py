import io
import zipfile

import pytest

from datasites_core.contracts import load_contract
from datasites_core.validate import validate
from datasites_pollution import eji

RANK_COLUMNS = [c for c in eji.RANKS.values() if "CBM" not in c]
HEAD_2022 = [
    "STATEFP",
    "COUNTYFP",
    "TRACTCE",
    "AFFGEOID",
    "GEOID",
    "COUNTY",
    "StateAbbr",
    "E_TOTPOP",
    "F_HVM",
    *RANK_COLUMNS,
]
HEAD_2024 = ["STATEFP", "COUNTYFP", "TRACTCE", "AFFGEOID", "GEOID", "GEOID_2020", "COUNTY", "STATEABBR", "E_TOTPOP", "F_HVM",
             *RANK_COLUMNS, "RPL_EJI_CBM", "RPL_CBM"]  # fmt: skip


def zipped(year, header, rows):
    text = "\n".join(",".join(r) for r in [header, *rows]) + "\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"EJI_{year}_United_States/EJI_{year}_United_States.csv", text)
    return buf.getvalue()


def row_2022(state="1", county="133", tract="965900", abbr="AL", rank="0.5"):
    aff = f"1400000US{state.zfill(2)}{county}{tract}"
    return [
        state,
        county,
        tract,
        aff,
        f"{int(state)}{county}{tract}",
        "Winston",
        abbr,
        "2267",
        "5",
    ] + [rank] * len(RANK_COLUMNS)


def row_2024(geoid="09140360400", geoid_2020="09005360400", rank="0.25"):
    return (
        [
            "09",
            geoid[2:5],
            geoid[5:],
            "140000US" + geoid,
            geoid,
            geoid_2020,
            "Capitol",
            "CT",
            "100",
            "-999",
        ]
        + [rank] * len(RANK_COLUMNS)
        + ["-999", "0.9"]
    )


@pytest.fixture(autouse=True)
def small(monkeypatch):
    monkeypatch.setattr(eji, "MIN_ROWS", {2022: 1, 2024: 1})


def build(r22, r24):
    return eji.transform(
        {
            "eji-2022": zipped(2022, HEAD_2022, r22),
            "eji-2024": zipped(2024, HEAD_2024, r24),
        }
    )


def test_both_editions_read_as_published():
    table = build([row_2022(), row_2022(tract="965800", abbr="")], [row_2024()])
    contract = load_contract("pollutiondata/environmental-justice-index")
    assert table.columns == contract.columns
    assert [
        e
        for e in validate(contract, table, None).errors
        if "rows, the contract requires" not in e
    ] == []
    a, b, c = table.sort("edition", "tract").rows(named=True)
    assert (
        a["tract"],
        a["state"],
        a["eji"],
        a["health_flags"],
        a["eji_with_climate"],
    ) == ("01133965800", "AL", 0.5, 5, None)
    assert b["tract"] == "01133965900" and b["tract_2020"] is None
    assert (
        c["tract"],
        c["tract_2020"],
        c["population"],
        c["health_flags"],
        c["climate_burden"],
    ) == ("09140360400", "09005360400", 100, None, 0.9)
    assert c["status"] == "original" and c["source_url"] == eji.EDITIONS[2024]


def test_a_tract_code_that_disagrees_with_its_parts_stops_the_run():
    bad = row_2022()
    bad[3] = "1400000US01133000000"
    with pytest.raises(ValueError, match="disagree"):
        build([bad], [row_2024()])


def test_a_state_code_with_no_abbreviation_anywhere_stops_the_run():
    with pytest.raises(ValueError, match="no abbreviation"):
        build([row_2022(abbr="")], [row_2024()])


def test_a_missing_column_stops_the_run():
    with pytest.raises(ValueError, match="missing"):
        eji.transform(
            {
                "eji-2022": zipped(2022, HEAD_2022[:-1], [row_2022()[:-1]]),
                "eji-2024": zipped(2024, HEAD_2024, [row_2024()]),
            }
        )


def test_too_few_tracts_stops_the_run(monkeypatch):
    monkeypatch.setattr(eji, "MIN_ROWS", {2022: 2, 2024: 1})
    with pytest.raises(ValueError, match="expected at least"):
        build([row_2022()], [row_2024()])


def test_archives_and_codes_that_look_wrong_stop_the_run():
    with pytest.raises(ValueError, match="expected one national CSV"):
        eji.read_csv(2024, zipped(2022, HEAD_2022, [row_2022()]))
    with pytest.raises(ValueError, match="tract ids are not unique"):
        build([row_2022(), row_2022()], [row_2024()])
