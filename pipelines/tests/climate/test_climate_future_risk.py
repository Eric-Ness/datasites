import io
import zipfile
from xml.sax.saxutils import escape

import pytest

from datasites_climate import future_risk_index as fri
from datasites_core.contracts import load_contract
from datasites_core.validate import validate


def xlsx(rows):
    """A minimal workbook, one sheet of inline strings: what calamine reads from FEMA's datasheet."""

    def cell(r, c, v):
        col = ""
        c += 1
        while c:
            c, rem = divmod(c - 1, 26)
            col = chr(65 + rem) + col
        return f'<c r="{col}{r + 1}" t="inlineStr"><is><t>{escape(v)}</t></is></c>'

    sheet = "".join(
        f'<row r="{r + 1}">{"".join(cell(r, c, v) for c, v in enumerate(row))}</row>'
        for r, row in enumerate(rows)
    )
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    files = {
        "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>",
        "_rels/.rels": f'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="r1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<?xml version="1.0"?><workbook {ns} xmlns:r="{rel}"><sheets>'
        '<sheet name="NRI-FR Master Datasheet" sheetId="1" r:id="r1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="r1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<?xml version="1.0"?><worksheet {ns}><sheetData>{sheet}</sheetData></worksheet>',
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def header():
    cols = list(fri.ID_COLUMNS)
    for hz in fri.HAZARDS:
        cols += [f"{hz}_{s}" for s in ("EALT", "EALR", "RISKV", "RISKR", "RISKS")]
        for model in ["L95", "L99", "N95", "N99"] if hz == "EXHT" else [""]:
            for sc in fri.SCENARIOS:
                pre = f"{hz}_{model}_{sc}" if model else f"{hz}_{sc}"
                cols += [
                    f"{pre}_{s}" for s in ("HM", "PRISKS", "PRISKR", "PALR", "DELTAR")
                ]
    return cols


def county_row(cols, fips="01001", value="1.5"):
    ids = {
        "OBJECTID": "1",
        "NRI_ID": f"C{fips}",
        "STATE": "Alabama",
        "STATEABBRV": "AL",
        "COUNTY": "Autauga",
        "STCOFIPS": fips,
    }
    out = []
    for c in cols:
        if c in ids:
            out.append(ids[c])
        elif c.endswith(("R", "DELTAR")) and not c.endswith("EALT"):
            out.append("Relatively Low")
        else:
            out.append(value)
    return out


def test_header_matches_the_workbook_layout():
    assert len(header()) == 191


def test_one_row_per_county_hazard_model_and_projection(monkeypatch):
    monkeypatch.setattr(fri, "MIN_COUNTIES", 2)
    cols = header()
    out = fri.transform(
        {"datasheet": xlsx([cols, county_row(cols), county_row(cols, "56045", "NA")])}
    )
    assert len(out) == 2 * 37
    heat = out.filter(county="01001", hazard="extreme-heat")
    assert sorted(set(heat["model"])) == [
        "loca-95th",
        "loca-99th",
        "nex-95th",
        "nex-99th",
        "standard",
    ]
    current = out.filter(county="01001", hazard="drought", projection="current").row(
        0, named=True
    )
    assert (
        current["expected_annual_loss"] == 1.5 and current["hazard_multiplier"] is None
    )
    assert (
        current["annual_loss_rating"] == "Relatively Low"
        and current["change_rating"] is None
    )
    later = out.filter(
        county="01001", hazard="wildfire", projection="late-century-higher"
    ).row(0, named=True)
    assert (
        later["hazard_multiplier"] == 1.5
        and later["risk_value"] is None
        and later["model"] == "standard"
    )
    assert out.filter(county="56045")["risk_score"].null_count() == 37
    assert out["state"].unique().to_list() == ["AL"]


def test_contract_validates_the_sample(monkeypatch):
    monkeypatch.setattr(fri, "MIN_COUNTIES", 2)
    cols = header()
    out = fri.transform(
        {"datasheet": xlsx([cols, county_row(cols), county_row(cols, "01003")])}
    )
    contract = load_contract("climatedata/future-risk-index")
    errors = [
        e
        for e in validate(contract, out, None).errors
        if "rows, the contract requires" not in e
    ]
    assert errors == []


def test_unknown_column_is_refused(monkeypatch):
    monkeypatch.setattr(fri, "MIN_COUNTIES", 1)
    cols = header() + ["WNTW_EALT"]
    with pytest.raises(ValueError, match="unexpected column WNTW_EALT"):
        fri.transform({"datasheet": xlsx([cols, county_row(cols)])})


def test_missing_block_is_refused(monkeypatch):
    monkeypatch.setattr(fri, "MIN_COUNTIES", 1)
    cols = [c for c in header() if not c.startswith("EXHT_N99_LATE_HIGHER")]
    with pytest.raises(ValueError, match="column blocks"):
        fri.transform({"datasheet": xlsx([cols, county_row(cols)])})


def test_county_code_must_match_nri_id(monkeypatch):
    monkeypatch.setattr(fri, "MIN_COUNTIES", 1)
    cols = header()
    row = county_row(cols)
    row[cols.index("NRI_ID")] = "C01003"
    with pytest.raises(ValueError, match="matching NRI_ID"):
        fri.transform({"datasheet": xlsx([cols, row])})
