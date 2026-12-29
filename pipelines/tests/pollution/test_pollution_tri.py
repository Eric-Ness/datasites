"""toxic-releases: TRI Basic Plus file 1a counted by county, state and nation.

The fixtures are written here with the column names of US_1a_1987.txt (only the columns the pipeline reads, plus one
it must ignore) and zipped like the real files.
"""

from __future__ import annotations

import dataclasses
import zipfile
from datetime import datetime, timezone

import pytest

from datasites_core.contracts import load_contract
from datasites_core.validate import validate
from datasites_pollution import tri

NAMES = [
    "1. FORM TYPE", "2. REPORTING YEAR", "9. TRIFD", "13. FACILITY COUNTY", "14. FACILITY STATE",
    "30. PUBLIC CONTACT NAME", "84. CLASSIFICATION", "85. UNIT OF MEASURE", "86. HAZARDOUS AIR POLLUTANT - HAPS",
    "87. CARCINOGEN", "88. PFAS_IND", "118. TOTAL AIR EMISSIONS", "174. TOTAL SURFACE WATER DISCHARGE",
    "158. TOTAL DISCHARGES TO STREAM G",
    "164. TOTAL DISCHARGES TO STREAM H", "170. TOTAL DISCHARGES TO STREAM I", "187. TOTAL ON-SITE UNDERGROUND INJECTION", "220. TOTAL ON-SITE LAND RELEASES", "221. TOTAL ON-SITE RELEASES",
    "246. TOTAL TRANSFERRED OFF SITE FOR DISPOSAL", "20251105",
]  # fmt: skip
# form, facility, county, state, classification, unit, hap, carcinogen, pfas, air, water, underground, land (incl. underground), off-site
REPORTS = [
    ("R", "F1", "KANE", "IL", "TRI", "Pounds", "YES", "YES", "NO", 100, 20, 30, 80, 5),
    ("R", "F1", "KANE", "IL", "PBT", "Pounds", "NO", "NO", "NO", 1, 0, 0, 0, 2),
    ("A", "F2", "KANE", "IL", "TRI", "Pounds", "YES", "NO", "NO", "", "", "", "", ""),
    (
        "R",
        "F3",
        "BALTIMORE (CITY)",
        "MD",
        "Dioxin",
        "Grams",
        "NO",
        "YES",
        "NO",
        453.59237,
        0,
        0,
        0,
        0,
    ),
    ("R", "F4", "BALTIMORE", "MD", "TRI", "Pounds", "NO", "NO", "YES", 7, 0, 0, 0, 0),
    ("R", "F5", "HARTFORD", "CT", "TRI", "Pounds", "NO", "NO", "NO", 9, 0, 0, 0, 0),
]


def tri_zip(path, reports=REPORTS, year="2024", names=NAMES, streams=("", "", "")):
    lines = ["\t".join(names)]
    for (
        form,
        fac,
        county,
        state,
        cls,
        unit,
        hap,
        carc,
        pfas,
        air,
        water,
        inj,
        land,
        off,
    ) in reports:
        total = "" if air == "" else air + water + land
        cells = [
            form,
            year,
            fac,
            county,
            state,
            'JO "X" DOE',
            cls,
            unit,
            hap,
            carc,
            pfas,
            air,
            water,
            *streams,
            inj,
            land,
            total,
            off,
        ]
        lines.append(
            "\t".join(map(str, cells)) + "\t \t"
        )  # the real rows end in spare cells
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"US_1a_{year}.txt", "\r\n".join(lines) + "\r\n")
        zf.writestr(f"US_1b_{year}.txt", "other\r\n")
    return path


def read(tmp_path, reports=REPORTS, **kw):
    return tri.read_zip(
        tri_zip(tmp_path / "z.zip", reports, **kw), "2024", "u", "m", tmp_path
    )


def row(table, location, chemicals="all"):
    found = table.filter(
        (table["location"] == location) & (table["chemicals"] == chemicals)
    )
    assert len(found) == 1, (location, chemicals)
    return found.row(0, named=True)


def test_a_county_counts_reports_facilities_and_pounds(tmp_path):
    kane = row(read(tmp_path), "us-county-17089")
    assert (kane["facilities"], kane["reports"], kane["form_a_reports"]) == (2, 3, 1)
    assert (kane["air"], kane["water"], kane["underground"]) == (101, 20, 30)
    assert (kane["on_site"], kane["off_site"], kane["total"]) == (201, 7, 208)


def test_land_leaves_out_underground_injection(tmp_path):
    """EPA's on-site land total includes injection (2024 file layout, every year checked 2026-12-02)."""
    kane = row(read(tmp_path), "us-county-17089")
    assert kane["land"] == 50
    assert (
        kane["air"] + kane["water"] + kane["underground"] + kane["land"]
        == kane["on_site"]
    )


def test_receiving_streams_past_the_sixth_are_added(tmp_path):
    """EPA's totals stop at stream F (docs in tri.py); a 2020 report had 311 pounds in the total and 661 in all."""
    table = read(
        tmp_path,
        [
            (
                "R",
                "F1",
                "KANE",
                "IL",
                "TRI",
                "Pounds",
                "NO",
                "NO",
                "NO",
                10,
                311,
                0,
                0,
                0,
            )
        ],
        streams=(300, 50, 0),
    )
    kane = row(table, "us-county-17089")
    assert (kane["water"], kane["on_site"], kane["total"]) == (661, 671, 671)


def test_dioxins_are_converted_from_grams_and_count_as_pbt(tmp_path):
    table = read(tmp_path)
    assert row(table, "us-county-24510")["air"] == 1.0
    assert row(table, "usa", "pbt")["reports"] == 2


def test_groups_follow_the_flags(tmp_path):
    table = read(tmp_path)
    assert row(table, "usa", "carcinogen")["reports"] == 2
    assert row(table, "usa", "hazardous-air-pollutant")["reports"] == 2
    assert row(table, "usa", "pfas")["total"] == 7
    assert row(table, "usa")["total"] == 225


@pytest.mark.parametrize(
    ("state", "name", "fips"),
    [
        ("MD", "BALTIMORE (CITY)", "24510"), ("MD", "BALTIMORE", "24005"), ("CT", "HARTFORD", "09003"),
        ("NM", "DONA ANA", "35013"), ("PR", "MAYAGUEZ MUNICIPIO", "72097"), ("WI", "JUNEAU BOROUGH", "55057"),
        ("WI", "ST. CROIX ISLAND", "55109"), ("VI", "ST. CROIX ISLAND", "78010"), ("OK", "CADDO PARISH", "40015"),
        ("LA", "CADDO", "22017"), ("VA", "BEDFORD (CITY)", "51515"), ("VA", "BEDFORD", "51019"),
        ("AK", "ALEUTIANS WEST CENSUS ARE", "02016"),
        ("AK", "SOUTHEAST FAIRBANKS CENSU", "02240"),
    ],
)  # fmt: skip
def test_county_names(state, name, fips):
    assert tri.county_id(state, name) == f"us-county-{fips}"


def test_an_unknown_county_stops_the_run_when_it_is_common(tmp_path):
    assert tri.county_id("IL", "ATLANTIS") is None
    with pytest.raises(ValueError, match="no known county"):
        read(
            tmp_path,
            [
                (
                    "R",
                    "F1",
                    "ATLANTIS",
                    "IL",
                    "TRI",
                    "Pounds",
                    "NO",
                    "NO",
                    "NO",
                    1,
                    0,
                    0,
                    0,
                    0,
                )
            ],
        )


def test_a_rare_unknown_county_still_counts_for_its_state(tmp_path):
    lost = (
        "R",
        "F9",
        "ATLANTIS",
        "IL",
        "TRI",
        "Pounds",
        "NO",
        "NO",
        "NO",
        1000,
        0,
        0,
        0,
        0,
    )
    table = read(tmp_path, [REPORTS[0]] * 999 + [lost])
    assert (
        row(table, "us-il")["reports"] == 1000
        and row(table, "us-county-17089")["reports"] == 999
    )


def test_layout_changes_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="no column"):
        read(tmp_path, names=[n.replace("CARCINOGEN", "CANCER") for n in NAMES])
    with pytest.raises(ValueError, match="unexpected year"):
        tri.aggregate(_text(tmp_path, "2023"), "2024", "u", "m")
    with pytest.raises(ValueError, match="unexpected unit"):
        read(tmp_path, [(*REPORTS[0][:5], "Tons", *REPORTS[0][6:])])
    with pytest.raises(ValueError, match="more than the land total"):
        read(tmp_path, [(*REPORTS[0][:12], 10, 5)])


def _text(tmp_path, year):
    with zipfile.ZipFile(tri_zip(tmp_path / "y.zip", year=year)) as zf:
        zf.extract(f"US_1a_{year}.txt", tmp_path)
    return tmp_path / f"US_1a_{year}.txt"


def test_a_stray_tab_in_a_text_field_is_realigned_and_a_short_row_rejected(tmp_path):
    good = tri_zip(tmp_path / "g.zip")
    with zipfile.ZipFile(good) as zf:
        text = zf.read("US_1a_2024.txt").decode()
    want = tri.read_zip(good, "2024", "u", "m", tmp_path)

    def again(changed):
        path = tmp_path / "c.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("US_1a_2024.txt", changed)
        return tri.read_zip(path, "2024", "u", "m", tmp_path)

    assert again(text.replace('JO "X" DOE', 'JO "X"\tDOE', 1)).equals(want)
    with pytest.raises(ValueError, match="cells, expected"):
        again(text.replace('JO "X" DOE', 'JO "X"\nDOE', 1))
    with pytest.raises(ValueError, match="stray tabs"):
        again(text + (text.splitlines()[1].replace('JO "X"', 'JO\t"X"') + "\r\n") * 11)


def test_contact_names_are_never_kept(tmp_path):
    assert b"DOE" not in tri.to_bytes(read(tmp_path))


def test_raw_round_trips(tmp_path):
    table = read(tmp_path)
    assert tri.from_bytes(tri.to_bytes(table)).equals(table)


PAGE = "".join(
    f'<option value="/system/files/other-files/2025-11/us_{y}{"_0" if y == 2010 else ""}.zip">{y}</option>'
    for y in range(1987, 2025)
)


def test_year_links():
    links = tri.year_links(PAGE)
    assert sorted(links) == list(range(1987, 2025))
    assert (
        links[2010]
        == "https://www.epa.gov/system/files/other-files/2025-11/us_2010_0.zip"
    )
    with pytest.raises(ValueError, match="missing"):
        tri.year_links(PAGE.replace("us_2001", "xx_2001"))
    with pytest.raises(ValueError, match="lists no"):
        tri.year_links("<html></html>")


class FakeContext:
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)

    def __init__(self, previous=None):
        self.blobs = previous or {}

    def get(self, url):
        assert url == tri.PAGE
        return PAGE.encode()

    def previous_files(self):
        return {f"table/{y}.csv": {"blob": f"hash-{y}"} for y in self.blobs} | {
            "table/2024.json": {"blob": "json"}
        }

    def read_blob(self, sha):
        return self.blobs.get(sha.removeprefix("hash-"))


@pytest.fixture
def source(monkeypatch):
    modified = {y: f"t-{y}" for y in range(1987, 2025)}
    downloads: list[int] = []
    year_of = lambda url: int(url.rsplit("us_", 1)[1][:4])  # noqa: E731

    def download(url, dest):
        downloads.append(year_of(url))
        tri_zip(dest, year=str(year_of(url)))
        return modified[year_of(url)]

    monkeypatch.setattr(tri, "probe", lambda url: modified[year_of(url)])
    monkeypatch.setattr(tri, "download", download)
    return modified, downloads


def test_only_a_changed_year_is_downloaded_again(source):
    modified, downloads = source
    first = tri.collect(FakeContext())
    assert downloads == list(range(1987, 2025))
    downloads.clear()
    modified[2011] = "t-2011-revised"
    again = tri.collect(FakeContext(first))
    assert downloads == [2011]
    assert all((again[y] == first[y]) == (y != "2011") for y in again)


def test_output_passes_the_contract(source):
    contract = load_contract("pollutiondata/toxic-releases")
    excerpt = dataclasses.replace(
        contract, checks=dataclasses.replace(contract.checks, min_rows=10)
    )
    report = validate(excerpt, tri.transform(tri.collect(FakeContext())), None)
    assert report.status == "pass", report.as_dict()


def test_more_broken_files_are_rejected(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="two files for 2010"):
        tri.year_links(PAGE + '<a href="/other/us_2010.zip">')
    path = tmp_path / "other.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("readme.txt", "x")
    with pytest.raises(ValueError, match="expected one file 1a"):
        tri.read_zip(path, "2024", "u", "m", tmp_path)
    dioxin = next(r for r in REPORTS if r[4] == "Dioxin")
    with pytest.raises(ValueError, match="dioxins not in grams"):
        read(tmp_path, [*REPORTS, (*dioxin[:5], "Pounds", *dioxin[6:])])


def test_parts_that_do_not_add_up_to_the_total_are_rejected(tmp_path):
    text = _text(tmp_path, "2024").read_text(encoding="utf-8")
    lines = text.splitlines()
    at = NAMES.index("221. TOTAL ON-SITE RELEASES")
    cells = lines[1].split("\t")
    cells[at] = str(float(cells[at]) + 50)
    lines[1] = "\t".join(cells)
    path = tmp_path / "edited.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="don't add up"):
        tri.aggregate(path, "2024", "u", "m")
