import io
import zipfile

import polars as pl
import pytest

from datasites_core.contracts import load_contract
from datasites_core.validate import validate
from datasites_pollution import echo_facilities as echo

HEADER = sorted({"REGISTRY_ID", "FAC_STATE", *echo.PROGRAM_IDS, *echo.FLAGS, *echo.TEXT, *echo.YES, *echo.INTS, *echo.FLOATS, *echo.DATES})


def exporter(rows):
    lines = [",".join(f'"{h}"' for h in HEADER)]
    for r in rows:
        lines.append(",".join(f'"{r.get(h, "")}"' if r.get(h, "") != "" else "" for h in HEADER))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ECHO_EXPORTER.csv", "\n".join(lines) + "\n")
    return buf.getvalue()


def facility(**kw):
    base = {"REGISTRY_ID": "110000000001", "FAC_STATE": "VA", "FAC_NAME": "PLANT, INC", "FAC_INSPECTION_COUNT": "0",
            "FAC_TOTAL_PENALTIES": "0", "FAC_COMPLIANCE_STATUS": "No Violation Identified", "AIR_FLAG": "N",
            "FAC_LAT": "37.5", "FAC_LONG": "-77.4"}  # fmt: skip
    return {**base, **kw}


@pytest.fixture(autouse=True)
def small(monkeypatch):
    monkeypatch.setattr(echo, "MIN_FACILITIES", 1)
    monkeypatch.setattr(echo, "MIN_ROWS", 1)


def test_keeps_only_facilities_with_a_record():
    out = echo.transform({"exporter": exporter([
        facility(REGISTRY_ID="1", FAC_INSPECTION_COUNT="2", FAC_DATE_LAST_INSPECTION="03/09/2026", AIR_FLAG="Y"),
        facility(REGISTRY_ID="2"),  # nothing on record: left out
        facility(REGISTRY_ID="3", FAC_COMPLIANCE_STATUS="Significant Violation", FAC_STATE=""),
        facility(REGISTRY_ID="", NPDES_IDS="VA0001234", FAC_TOTAL_PENALTIES="1500.5", FAC_LAST_PENALTY_AMT=".01"),
    ])})  # fmt: skip
    assert out["facility_id"].to_list() == ["1", "VA0001234", "3"]  # by state, then id; "none" sorts last
    one = out.filter(facility_id="1").row(0, named=True)
    assert one["inspections"] == 2 and one["air"] is True and str(one["last_inspection"]) == "2026-03-09"
    assert one["name"] == "PLANT, INC" and one["latitude"] == 37.5
    assert out.filter(facility_id="3")["state"].item() == "none"
    npdes = out.filter(facility_id="VA0001234").row(0, named=True)
    assert npdes["registry_id"] is None and npdes["total_penalties"] == 1500.5 and npdes["last_penalty"] == 0.01


def test_contract_validates_the_sample():
    out = echo.transform({"exporter": exporter([facility(FAC_INSPECTION_COUNT="1")])})
    errors = validate(load_contract("pollutiondata/echo-facilities"), out, None).errors
    assert [e for e in errors if "rows, the contract requires" not in e] == []


def test_missing_column_is_refused():
    body = exporter([facility(FAC_INSPECTION_COUNT="1")]).replace(b"FEC_CASE_IDS", b"FEC_CASES")
    with pytest.raises(Exception):
        echo.transform({"exporter": body})


def test_repeated_ids_are_refused():
    rows = [facility(FAC_INSPECTION_COUNT="1"), facility(FAC_INSPECTION_COUNT="3")]
    with pytest.raises(ValueError, match="repeat"):
        echo.transform({"exporter": exporter(rows)})


def test_dates_must_be_epa_format():
    with pytest.raises(pl.exceptions.InvalidOperationError):
        echo.transform({"exporter": exporter([facility(FAC_INSPECTION_COUNT="1", FAC_DATE_LAST_INSPECTION="2026-03-09")])})


def test_exports_that_look_wrong_are_refused(monkeypatch):
    good = exporter([facility(FAC_INSPECTION_COUNT="1")])
    other = io.BytesIO()
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("readme.txt", "x")
    with pytest.raises(ValueError, match="expected ECHO_EXPORTER.csv"):
        echo.read_exporter(other.getvalue())
    monkeypatch.setattr(echo, "MIN_FACILITIES", 2)
    with pytest.raises(ValueError, match="1 facilities, expected at least 2"):
        echo.read_exporter(good)
    monkeypatch.setattr(echo, "MIN_FACILITIES", 1)
    monkeypatch.setattr(echo, "MIN_ROWS", 2)
    with pytest.raises(ValueError, match="kept 1 facilities, expected at least 2"):
        echo.transform({"exporter": good})
    monkeypatch.setattr(echo, "FLAGS", [*echo.FLAGS, "NEW_FLAG"])
    with pytest.raises(ValueError, match="columns \\['NEW_FLAG'\\] are missing"):
        echo.read_exporter(good)
