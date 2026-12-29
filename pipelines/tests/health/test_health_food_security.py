import io
import math
import zipfile

import polars as pl
import pytest

from datasites_core.contracts import load_contract
from datasites_core.validate import validate
from datasites_health import food_insecurity, food_insecurity_states
from datasites_health import food_security as fs


def zipped(name, lines):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, "\n".join(lines) + "\n")
    return buf.getvalue()


def put(line, span, text):
    a, b = span
    width = b - a + 1
    return line[: a - 1] + text.rjust(width)[:width] + line[b:]


def person(year, hh, fips, supint, status, weight, qstnum):
    (w, s, f) = fs.LAYOUT[year]
    line = " " * 1300
    line = put(line, fs.HRHHID, f"{hh:015d}")
    line = put(line, fs.HRHHID2, "00011")
    line = put(line, fs.GESTFIPS, fips)
    line = put(line, s, supint)
    line = put(line, f, status)
    line = put(line, w, str(weight))
    return put(line, fs.QSTNUM, f"{qstnum:05d}")


def rep_line(qstnum, weights, width=10):
    return f"{qstnum:5d}  " + "".join(f"{w:{width}d}" for w in weights)


def test_households_keep_one_record_per_supplement_household(monkeypatch):
    monkeypatch.setattr(fs, "MIN_HOUSEHOLDS", 1)
    lines = [
        person(2024, 1, "02", "1", "1", 10000, 11),
        person(2024, 1, "02", "1", "1", 10000, 11),  # a second person in household 1
        person(2024, 2, " 2", "1", "3", 20000, 12),  # state code without its zero, as in 2020
        person(2024, 3, "02", "2", "-1", 30000, 13),  # supplement noninterview
        person(2024, 4, "02", "1", "-9", 40000, 14),  # no valid answers: left out, as ERS does
    ]
    hh = fs.households(2024, zipped("dec24pub.dat", lines))
    assert hh.select("fips", "status", "weight", "qstnum").rows() == [("02", 1, 10000, 11), ("02", 3, 20000, 12)]


def test_unexpected_status_codes_mean_a_wrong_layout(monkeypatch):
    monkeypatch.setattr(fs, "MIN_HOUSEHOLDS", 1)
    lines = [person(2024, 1, "02", "1", "7", 10000, 11)]
    with pytest.raises(ValueError, match="unexpected HRFS12M1 codes"):
        fs.households(2024, zipped("dec24pub.dat", lines))


@pytest.mark.parametrize("width", [9, 10])
def test_replicate_weights_in_both_record_widths(width):
    weights = list(range(100, 100 + 161))
    rep = fs.replicates(2024, zipped("rep.dat", [rep_line(11, weights, width), rep_line(12, weights, width)]))
    assert rep.row(0)[:3] == (11, 100.0, 101.0) and rep.width == 162


def test_estimates_and_replicate_margin_of_error():
    # two households: one food secure (weight 3), one very low (weight 1); replicate 1 shifts weight, the rest repeat r0
    r_secure = [3.0, 2.0] + [3.0] * 159
    r_vlfs = [1.0, 2.0] + [1.0] * 159
    frame = pl.DataFrame(
        {
            "location": ["us-ak", "us-ak"],
            "status": [1, 3],
            "weight": [30000, 10000],
            "year": [2024, 2024],
            **{f"r{i}": [r_secure[i], r_vlfs[i]] for i in range(161)},
        },
        schema_overrides={"status": pl.Int8},
    )
    e = fs.estimates(frame, "location").row(0, named=True)
    assert e["food_insecure"] == e["very_low"] == 25.0
    assert e["households"] == 4 / fs.WEIGHT_SCALE * 1  # r0 total over one year
    assert e["food_insecure_moe"] == pytest.approx(1.645 * math.sqrt(4 / 160 * (50.0 - 25.0) ** 2))
    assert e["interviewed"] == 2 and e["check"] == 0


def test_contract_validates_a_sample():
    out = pl.DataFrame(
        {
            "series": ["annual", "three-year"],
            "location": ["usa", "us-ak"],
            "date": ["2024", "2024"],
            "first_year": [2024, 2022],
            "households": [133000000, 283336],
            "interviewed": [32655, 1143],
            "food_insecure": [13.7, 13.0],
            "food_insecure_moe": [0.4, 2.5],
            "very_low": [5.4, 6.5],
            "very_low_moe": [0.2, 2.1],
        }
    ).select(food_insecurity_states.COLUMNS)
    contract = load_contract("healthdata/food-insecurity-states")
    assert [e for e in validate(contract, out, None).errors if "rows, the contract requires" not in e] == []


def xlsx(rows):
    cells = "".join(
        f'<row r="{r + 1}">'
        + "".join(f'<c r="{chr(65 + c)}{r + 1}" t="inlineStr"><is><t>{v}</t></is></c>' for c, v in enumerate(row))
        + "</row>"
        for r, row in enumerate(rows)
    )
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    files = {
        "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        "_rels/.rels": f'<?xml version="1.0"?><Relationships xmlns="{pkg}"><Relationship Id="r1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<?xml version="1.0"?><workbook xmlns="{main}" xmlns:r="{rel}"><sheets><sheet name="Trends" sheetId="1" r:id="r1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<?xml version="1.0"?><Relationships xmlns="{pkg}"><Relationship Id="r1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<?xml version="1.0"?><worksheet xmlns="{main}"><sheetData>{cells}</sheetData></worksheet>',
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def trends_rows(years=range(2001, 2025)):
    return [
        ["Trends in the prevalence of food insecurity and very low food security in U.S. households, 2001-2024", "", ""],
        ["Year", "Food insecurity", "Very low food security"],
        *[[str(y), "11.1", "4.1"] for y in years],
        ["Source: USDA, Economic Research Service", "", ""],
    ]


def test_national_series_as_published():
    out = food_insecurity.transform({"trends": xlsx(trends_rows())})
    assert len(out) == 24 and out.row(0) == ("households", "usa", "2001", 11.1, 4.1)
    assert validate(load_contract("healthdata/food-insecurity"), out, None).errors == []


def test_trends_layout_change_is_refused():
    with pytest.raises(ValueError, match="unexpected layout"):
        fs.read_trends(xlsx(trends_rows(range(2001, 2010))))


def test_early_years_use_the_public_weight_and_drop_2007s_unasked_households(monkeypatch):
    monkeypatch.setattr(fs, "MIN_HOUSEHOLDS", 1)
    lines = [
        person(2007, 1, "02", "1", "1", 30000, 0),
        person(2007, 1, "02", "1", "1", 30000, 0),  # a second person in household 1
        person(2007, 2, "02", "1", "3", 10000, 0),
        person(2007, 3, "02", "1", "-1", 50000, 0),  # not asked the questions in 2007's split sample
    ]
    frame = fs.year_frame(2007, zipped("cpsdec2007.dat", lines))
    assert frame.select("status", "weight", "r0").rows() == [(1, 30000, 30000.0), (3, 10000, 10000.0)]
    assert frame["qstnum"].null_count() == 2 and frame["location"].to_list() == ["us-ak", "us-ak"]
    e = fs.estimates(frame, "location").row(0, named=True)
    assert e["food_insecure"] == e["very_low"] == 25.0
    assert e["food_insecure_moe"] is None and e["very_low_moe"] is None


def test_unasked_code_outside_2007_means_a_wrong_layout(monkeypatch):
    monkeypatch.setattr(fs, "MIN_HOUSEHOLDS", 1)
    with pytest.raises(ValueError, match="unexpected HRFS12M1 codes"):
        fs.households(2008, zipped("cpsdec2008.dat", [person(2008, 1, "02", "1", "-1", 10000, 0)]))


def test_three_year_windows_do_not_cross_into_2010(monkeypatch):
    monkeypatch.setattr(fs, "MIN_HOUSEHOLDS", 1)
    years = [2008, 2009, 2010, 2011, 2012]
    monkeypatch.setattr(food_insecurity_states, "YEARS", years)
    # weights that give ERS's 11.1 and 4.1 percent: 889 secure, 70 low, 41 very low (thousandths)
    homes = [(1, "1", 8890000), (2, "2", 700000), (3, "3", 410000)]
    raw = {"trends": xlsx(trends_rows())}
    for y in years:
        raw[f"pub-{y}"] = zipped("pub.dat", [person(y, hh, "02", "1", s, w, hh) for hh, s, w in homes])
        if y >= 2010:
            raw[f"rep-{y}"] = zipped("rep.dat", [rep_line(hh, [w] * 161) for hh, _, w in homes])
    out = food_insecurity_states.transform(raw)
    assert out.filter(series="three-year")["date"].unique().to_list() == ["2012"]
    usa = {r["date"]: r for r in out.filter(series="annual", location="usa").iter_rows(named=True)}
    assert usa["2009"]["food_insecure"] == pytest.approx(11.1) and usa["2009"]["food_insecure_moe"] is None
    assert usa["2012"]["food_insecure_moe"] == 0
    report = validate(load_contract("healthdata/food-insecurity-states"), out, None)
    assert [e for e in report.errors if "rows, the contract requires" not in e] == []


def test_files_that_do_not_fit_the_layout_are_refused(monkeypatch):
    monkeypatch.setattr(fs, "MIN_HOUSEHOLDS", 1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a", "x")
        z.writestr("b", "x")
    with pytest.raises(ValueError, match="expected one file in the ZIP"):
        fs.unzip_one(buf.getvalue())
    pub = zipped("dec24pub.dat", [person(2024, 1, "02", "1", "1", 10000, 11)])
    with pytest.raises(ValueError, match="replicate weight file is needed"):
        fs.year_frame(2024, pub)
    with pytest.raises(ValueError, match="record lengths"):
        fs.year_frame(2024, pub, zipped("rep.dat", ["1" * 200]))
    with pytest.raises(ValueError, match="1 households have no replicate weights"):
        fs.year_frame(2024, pub, zipped("rep.dat", [rep_line(12, [10000] * 161)]))
    nowhere = zipped("dec24pub.dat", [person(2024, 1, "98", "1", "1", 10000, 11)])
    with pytest.raises(ValueError, match="unknown state codes \\['98'\\]"):
        fs.year_frame(2024, nowhere, zipped("rep.dat", [rep_line(11, [10000] * 161)]))
    twice = zipped(
        "dec24pub.dat", [person(2024, hh, "02", "1", "1", 10000, 11) for hh in (1, 2)]
    )
    with pytest.raises(ValueError, match="2 households, or QSTNUM repeats"):
        fs.households(2024, twice)
    year = min(fs.EARLY_YEARS)
    with pytest.raises(ValueError, match="households with no weight"):
        fs.households(
            year, zipped("early.dat", [person(year, 1, "02", "1", "1", 0, 0)])
        )
