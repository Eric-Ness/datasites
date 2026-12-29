"""Water Quality Portal: reducing archived result ZIPs to per-state files, and publishing them as two tables."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path

import polars as pl
import pytest

from datasites_core.contracts import load_contract
from datasites_core.validate import validate
from datasites_water import wqp, wqp_measures, wqp_reduce, wqp_sites

HEADER = [*wqp_reduce.COLUMNS, "ActivityCommentText"]


def result(site="ORG-1", char="Nitrate", value="1.5", unit="mg/L", date="2020-05-01", media="Water", activity="Sample-Routine",
           status="Accepted", condition="", fraction="Dissolved", org="ORG"):  # fmt: skip
    row = dict.fromkeys(HEADER, "")
    row.update({
        "MonitoringLocationIdentifier": site, "OrganizationIdentifier": org, "OrganizationFormalName": f"{org} lab",
        "MonitoringLocationName": f"{site} creek", "ProviderName": "STORET", "ActivityMediaName": media,
        "ActivityTypeCode": activity, "ActivityStartDate": date, "CharacteristicName": char,
        "ResultSampleFractionText": fraction, "ResultMeasureValue": value, "ResultMeasure/MeasureUnitCode": unit,
        "ResultStatusIdentifier": status, "ResultDetectionConditionText": condition,
        "ActivityCommentText": "a comment,\nwith a line break",
    })  # fmt: skip
    return row


def zipped(rows: list[dict[str, str]]) -> bytes:
    text = io.StringIO()
    w = csv.DictWriter(text, HEADER, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("resultphyschem.csv", text.getvalue())
    return out.getvalue()


def archive(src: Path, state: str, windows: dict[tuple[str, str], list[dict[str, str]]]) -> None:
    folder = src / "wqp"
    for (lo, hi), rows in windows.items():
        body = zipped(rows)
        sha = f"{abs(hash((state, lo, hi))):064d}"[-64:]
        name = f"wqp-{state}-{lo}-{hi}.zip"
        path = folder / "files" / sha / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        row = {"state": state, "from": lo, "to": hi, "rows": len(rows), "sha256": sha, "name": name, "bytes": len(body)}
        with (folder / "ledger.jsonl").open("a") as fh:
            fh.write(json.dumps(row) + "\n")


@pytest.fixture(autouse=True)
def measures(monkeypatch):
    monkeypatch.setattr(wqp_reduce, "MEASURES", {"nitrate": ["Nitrate"], "ph": ["pH"]})
    monkeypatch.setattr(wqp_reduce, "NON_DETECT", {"Not Detected"})


def test_a_state_reduces_to_sites_and_measures(tmp_path):
    archive(tmp_path, "10", {
        ("2019-01-01", "2019-12-31"): [result(value="1", date="2019-03-01"), result(char="Lead", value="3", date="2019-04-01")],
        ("2020-01-01", "2020-06-30"): [result(value="1"), result(value="2"), result(value="", condition="Not Detected"),
                                       result(value="9", status="Rejected"), result(value="8", activity="Quality Control Sample-Field Blank"),
                                       result(value="7", media="Sediment"), result(value="ND"), result(site="ORG-2", char="pH", value="7.1", unit="std units", fraction="")],
        ("2020-07-01", "2020-12-31"): [result(value="6", date="2020-08-01")],
    })  # fmt: skip
    done = wqp_reduce.reduce_state(tmp_path, "10")
    assert done["results"] == 11
    sites = pl.read_parquet(io.BytesIO(done["sites"]))
    one = sites.row(0, named=True)
    assert one["site_id"] == "ORG-1" and one["results"] == 10 and one["water_results"] == 9 and one["characteristics"] == 2
    assert (one["first_date"], one["last_date"]) == ("2019-03-01", "2020-08-01")
    m = pl.read_parquet(io.BytesIO(done["measures"]))
    rows = {(r["site_id"], r["measure"], r["year"]): r for r in m.iter_rows(named=True)}
    n2020 = rows["ORG-1", "nitrate", 2020]
    # 1, 2, a non-detect, an unparsable "ND" and 6 (the window split mid-year is combined); rejected, QC and sediment left out
    assert (n2020["results"], n2020["detected"], n2020["non_detects"]) == (5, 3, 1)
    assert (n2020["min"], n2020["median"], n2020["max"]) == (1, 2, 6)
    assert rows["ORG-1", "nitrate", 2019]["results"] == 1
    assert rows["ORG-2", "ph", 2020]["fraction"] == "" and ("ORG-1", "lead", 2019) not in rows


def test_reducing_twice_gives_the_same_bytes_and_no_new_ledger_rows(tmp_path):
    archive(tmp_path, "10", {("2020-01-01", "2020-12-31"): [result(), result(site="ORG-2", value="3")]})
    first = wqp_reduce.write(tmp_path, wqp_reduce.reduce_state(tmp_path, "10"))
    again = wqp_reduce.write(tmp_path, wqp_reduce.reduce_state(tmp_path, "10"))
    assert first == again
    assert len((tmp_path / "wqp-summary" / "ledger.jsonl").read_text().splitlines()) == 2


def test_a_short_zip_fails(tmp_path):
    archive(tmp_path, "10", {("2020-01-01", "2020-12-31"): [result()]})
    ledger = tmp_path / "wqp" / "ledger.jsonl"
    ledger.write_text(ledger.read_text().replace('"rows": 1', '"rows": 2'))
    with pytest.raises(ValueError, match="1 rows, the ledger says 2"):
        wqp_reduce.reduce_state(tmp_path, "10")


def test_a_window_later_split_is_read_once(tmp_path):
    archive(tmp_path, "10", {("2020-01-01", "2020-12-31"): [result(), result()]})
    archive(tmp_path, "10", {("2020-01-01", "2020-06-30"): [result()], ("2020-07-01", "2020-12-31"): [result(date="2020-09-09")]})
    assert [r["from"] for r, _ in wqp_reduce.files_of(tmp_path, "10")] == ["2020-01-01", "2020-07-01"]


def test_a_characteristic_in_two_measures_fails(monkeypatch):
    monkeypatch.setattr(wqp_reduce, "MEASURES", {"a": ["pH"], "b": ["pH"]})
    with pytest.raises(ValueError, match="two measures"):
        wqp_reduce._measure_of()


def stations_zip(rows: list[dict[str, str]]) -> bytes:
    text = io.StringIO()
    w = csv.DictWriter(text, wqp.STATION_COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("station.csv", text.getvalue())
    return out.getvalue()


def station(site, lat="39.1", lon="-75.5", county="001", state="10"):
    return {"MonitoringLocationIdentifier": site, "MonitoringLocationTypeName": "Stream", "HUCEightDigitCode": "02040207",
            "LatitudeMeasure": lat, "LongitudeMeasure": lon, "HorizontalCoordinateReferenceSystemDatumName": "NAD83",
            "CountryCode": "US", "StateCode": state, "CountyCode": county}  # fmt: skip


def raw_for(tmp_path) -> dict[str, bytes]:
    archive(tmp_path, "10", {("2020-01-01", "2020-12-31"): [result(), result(site="ORG-2", char="pH", value="7", unit="std units"),
                                                            result(site="ORG-3", value="2")]})  # fmt: skip
    archive(tmp_path, "44", {("2020-01-01", "2020-12-31"): [result(site="RI-1", value="0.4")]})
    raw = {}
    for state in ("10", "44"):
        done = wqp_reduce.reduce_state(tmp_path, state)
        raw[f"wqp-sites-{state}"], raw[f"wqp-measures-{state}"] = done["sites"], done["measures"]
    raw["wqp-stations-10"] = stations_zip([station("ORG-1"), station("ORG-2", lat="0", lon="0", county="000"), station("ORG-1", lat="")])
    raw["wqp-stations-44"] = stations_zip([station("RI-1", lat="41.8", lon="-71.4", county="007", state="44")])
    return raw


def test_sites_join_the_station_list_and_pass_the_contract(tmp_path):
    out = wqp_sites.transform(raw_for(tmp_path))
    rows = {r["site_id"]: r for r in out.iter_rows(named=True)}
    assert rows["ORG-1"]["latitude"] == 39.1 and rows["ORG-1"]["county_fips"] == "10001" and rows["ORG-1"]["region"] == "us-de"
    assert rows["ORG-2"]["latitude"] is None and rows["ORG-2"]["county_fips"] is None  # 0,0 is no position
    assert rows["ORG-3"]["site_type"] is None  # not in the station list
    assert rows["RI-1"]["region"] == "us-ri" and rows["RI-1"]["county_fips"] == "44007"
    report = validate(load_contract("waterdata/water-quality-sites"), out, None)
    assert [e for e in report.errors if "rows" not in e] == []


def test_measures_pass_the_contract(tmp_path):
    out = wqp_measures.transform(raw_for(tmp_path))
    assert out["region"].to_list() == ["us-de", "us-de", "us-de", "us-ri"]
    report = validate(load_contract("waterdata/water-quality-measures"), out, None)
    assert [e for e in report.errors if "rows" not in e] == []


def test_a_site_in_two_states_fails(tmp_path):
    raw = raw_for(tmp_path)
    raw["wqp-sites-44"] = raw["wqp-sites-10"]
    with pytest.raises(ValueError, match="two states"):
        wqp_sites.transform(raw)


def test_units_differing_only_in_the_litre_are_one_and_speciation_splits(tmp_path):
    archive(tmp_path, "10", {("2020-01-01", "2020-12-31"): [
        result(unit="mg/l", value="1"), result(unit="mg/L", value="3"), result(unit="mg/l as N", value="2"),
        dict(result(value="9"), MethodSpeciationName="as NO3"), result(unit="MG/L", value="4"),
    ]})  # fmt: skip
    m = pl.read_parquet(io.BytesIO(wqp_reduce.reduce_state(tmp_path, "10")["measures"]))
    got = {(r["speciation"], r["unit"]): r["results"] for r in m.iter_rows(named=True)}
    assert got == {("", "mg/L"): 2, ("", "mg/L as N"): 1, ("as NO3", "mg/L"): 1, ("", "MG/L"): 1}


def test_the_verifier_has_the_same_measures():
    path = Path(__file__).parents[3] / "scripts" / "verify" / "wqp-measures.json"
    copy = json.loads(path.read_text(encoding="utf8"))
    assert copy["measures"] == MEASURES_NOW and set(copy["non_detect"]) == NON_DETECT_NOW
    assert [tuple(p) for p in copy["unit_spellings"]] == [(p, s.replace("${1}", "$1")) for p, s in wqp_reduce.UNIT_SPELLINGS]


MEASURES_NOW, NON_DETECT_NOW = dict(wqp_reduce.MEASURES), set(wqp_reduce.NON_DETECT)  # before the fixture patches them


class LedgerCtx:
    def __init__(self, ledgers):
        self.ledgers = ledgers

    def archive_ledger(self, dataset):
        return self.ledgers.get(dataset, [])


def test_resources_name_the_newest_archived_file_of_each_state():
    summary = [
        {"name": "wqp-sites-10.parquet", "url": "derived:wqp-sites-10.parquet", "kind": "sites", "sha256": "a"},
        {"name": "wqp-measures-10.parquet", "url": "derived:wqp-measures-10.parquet", "kind": "measures", "sha256": "b"},
        {"name": "wqp-sites-10.parquet", "url": "derived:wqp-sites-10.parquet", "kind": "sites", "sha256": "c"},
    ]
    stations = [{"name": "wqp-stations-10.zip", "url": "https://www.waterqualitydata.us/data/Station/search?statecode=US:10", "sha256": "d"}]
    ctx = LedgerCtx({"wqp-summary": summary, "wqp-stations": stations})
    assert wqp_sites.resources(ctx) == {
        "wqp-sites-10": "archive:wqp-summary/derived:wqp-sites-10.parquet",
        "wqp-stations-10": "archive:wqp-stations/https://www.waterqualitydata.us/data/Station/search?statecode=US:10",
    }
    assert list(wqp_measures.resources(ctx)) == ["wqp-measures-10"]
    with pytest.raises(ValueError, match="no sites files"):
        wqp_sites.resources(LedgerCtx({}))


def test_archived_zips_of_another_shape_fail(tmp_path):
    two = tmp_path / "two.zip"
    with zipfile.ZipFile(two, "w") as z:
        z.writestr("a.csv", "x\n")
        z.writestr("b.csv", "x\n")
    with pytest.raises(ValueError, match="found 2"):
        wqp_reduce.read_zip(two)
    short = tmp_path / "short.zip"
    with zipfile.ZipFile(short, "w") as z:
        z.writestr("a.csv", ",".join(wqp_reduce.COLUMNS[1:]) + "\n")
    with pytest.raises(ValueError, match="are missing"):
        wqp_reduce.read_zip(short)


def test_a_state_with_no_results_gives_empty_tables():
    assert wqp_reduce.combine_sites([]).is_empty()
    assert dict(wqp_reduce.summarize_measures(pl.DataFrame()).schema) == dict(
        wqp_reduce.MEASURE_SCHEMA
    )


def test_the_reducer_covers_every_archived_state(tmp_path, monkeypatch, capsys):
    archive(tmp_path, "24", {("2020-01-01", "2020-12-31"): [result()]})
    archive(tmp_path, "10", {("2020-01-01", "2020-12-31"): [result(), result()]})
    assert wqp_reduce.states(tmp_path) == ["10", "24"]

    class InProcess:  # the real pool starts new processes, which would not see this test's measures
        def __init__(self, workers):
            assert workers == 4

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def map(self, fn, *args):
            return map(fn, *args)

    monkeypatch.setattr(wqp_reduce, "ProcessPoolExecutor", InProcess)
    assert wqp_reduce.main(["--src", str(tmp_path)]) == 0
    assert (
        len(capsys.readouterr().out.splitlines()) == 4
    )  # sites and measures for each state
    assert wqp_reduce.main(["--src", str(tmp_path), "--states", "24"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and all("from 1 results" in line for line in lines)  # that state only


def test_missing_or_unknown_archives_are_named():
    class Ctx:
        def archive_ledger(self, dataset):
            return (
                []
                if dataset == wqp.STATIONS
                else [
                    {"name": "s-10.parquet", "url": "u", "kind": "sites", "sha256": "a"}
                ]
            )

    with pytest.raises(ValueError, match="run datasites_water.wqp_reduce"):
        wqp.resources(Ctx(), "measures", stations=False)
    with pytest.raises(ValueError, match=f"archive/{wqp.STATIONS}/ is empty"):
        wqp.resources(Ctx(), "sites", stations=True)
    with pytest.raises(ValueError, match="state 98 is not in the registry"):
        wqp.read_parquets({"sites-98": b""}, "sites-")
    with pytest.raises(ValueError, match="no sites- files"):
        wqp.read_parquets({}, "sites-")
    with pytest.raises(ValueError, match="no station files"):
        wqp.read_stations({})
