"""echo-cases: ECHO's case_downloads.zip joined into one row per case.

The fixture ZIP is written here with the real file and column names (only the columns the pipeline reads, plus
CASE_DEFENDANTS, which must not reach the output).
"""

from __future__ import annotations

import io
import zipfile

import pytest

from datasites_core.contracts import load_contract
from datasites_core.validate import validate
from datasites_pollution import echo_cases

ENF = (
    "ACTIVITY_ID,CASE_NUMBER,CASE_NAME,REGION_CODE,FISCAL_YEAR,ACTIVITY_TYPE_DESC,ACTIVITY_STATUS_DESC,"
    "ACTIVITY_STATUS_DATE,ENF_OUTCOME_DESC,DOJ_DOCKET_NMBR,TOTAL_PENALTY_ASSESSED_AMT,TOTAL_COST_RECOVERY_AMT,"
    "TOTAL_COMP_ACTION_AMT,VOLUNTARY_SELF_DISCLOSURE_FLAG,MULTIMEDIA_FLAG\n"
    '11,05-2020-0001,"ACME PLANT, INC",05,2020,Judicial,Closed,03/15/2021,Consent Decree,90-5-1,25000,,1000,N,Y\n'
    "12,01-1999-0002,SMALL SHOP,01,1999,Administrative - Formal,Active, ,, ,,,,Y,N\n"
)
FILES = {
    "CASE_ENFORCEMENTS.csv": ENF,
    "CASE_PENALTIES.csv": "ACTIVITY_ID,FED_PENALTY,ST_LCL_PENALTY,TOTAL_SEP,PENALTY_COLLECTED_AMT\n11,20000,5000,0,25000\n",
    "CASE_PROGRAMS.csv": "ACTIVITY_ID,PROGRAM_DESC\n11,Clean Air Act\n11,Clean Water Act\n11,Clean Air Act\n",
    "CASE_LAW_SECTIONS.csv": "ACTIVITY_ID,STATUTE_CODE\n11,CWA\n11,CAA\n12,RCRA\n",
    "CASE_FACILITIES.csv": "ACTIVITY_ID,REGISTRY_ID,STATE_CODE\n11,110000000002,OH\n11,110000000001,IN\n12,,MA\n",
    "CASE_ENFORCEMENT_CONCLUSIONS.csv": "ACTIVITY_ID,SETTLEMENT_ENTERED_DATE\n11,06/01/2021\n11,02/01/2021\n11,\n",
    "CASE_DEFENDANTS.csv": "ACTIVITY_ID,CASE_NUMBER,DEFENDANT_NAME\n12,01-1999-0002,JANE PRIVATE PERSON\n",
}


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def small(monkeypatch):
    monkeypatch.setattr(echo_cases, "MIN_CASES", 1)


def test_joins_one_row_per_case():
    out = echo_cases.transform({"cases": _zip(FILES)})
    assert out.columns == echo_cases.COLUMNS
    assert out["case_number"].to_list() == ["01-1999-0002", "05-2020-0001"]  # sorted by fiscal year
    acme = out.row(1, named=True)
    assert acme["case_name"] == "ACME PLANT, INC"
    assert acme["penalty_assessed"] == 25000 and acme["cost_recovery"] is None
    assert acme["federal_penalty"] == 20000 and acme["penalty_collected"] == 25000
    assert acme["programs"] == "Clean Air Act; Clean Water Act"
    assert acme["statutes"] == "CAA; CWA"
    assert acme["registry_ids"] == "110000000001; 110000000002" and acme["facility_states"] == "IN; OH"
    assert acme["facility_count"] == 2
    assert str(acme["status_date"]) == "2021-03-15" and str(acme["first_settlement_entered"]) == "2021-02-01"
    assert acme["multimedia"] is True and acme["voluntary_disclosure"] is False
    shop = out.row(0, named=True)
    assert shop["status_date"] is None and shop["outcome"] is None and shop["federal_penalty"] is None
    assert shop["registry_ids"] is None and shop["facility_states"] == "MA" and shop["facility_count"] == 1
    assert shop["voluntary_disclosure"] is True


def test_no_defendant_names():
    out = echo_cases.transform({"cases": _zip(FILES)})
    text = out.write_csv()
    assert "JANE PRIVATE PERSON" not in text


def test_repeated_penalty_rows_fail():
    files = dict(FILES)
    files["CASE_PENALTIES.csv"] += "11,1,1,1,1\n"
    with pytest.raises(ValueError, match="more than one penalty"):
        echo_cases.transform({"cases": _zip(files)})


def test_missing_column_fails():
    files = dict(FILES)
    files["CASE_PROGRAMS.csv"] = "ACTIVITY_ID,PROGRAM_CODE\n11,CAA\n"
    with pytest.raises(ValueError, match="PROGRAM_DESC"):
        echo_cases.transform({"cases": _zip(files)})


def test_too_few_cases_fails(monkeypatch):
    monkeypatch.setattr(echo_cases, "MIN_CASES", 3)
    with pytest.raises(ValueError, match="2 cases"):
        echo_cases.transform({"cases": _zip(FILES)})


def test_contract_accepts_output():
    contract = load_contract("pollutiondata/echo-cases")
    out = echo_cases.transform({"cases": _zip(FILES)})
    report = validate(contract, out, None)
    errors = [e for e in report.errors if "rows" not in e]  # the contract's row floor is for the real file
    assert errors == [], errors
