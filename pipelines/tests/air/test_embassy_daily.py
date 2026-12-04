import pytest

from datasites_air import embassy_daily as ed
from datasites_core.contracts import load_contract
from datasites_core.validate import validate


def line(stamp, value, qc="Valid", site="Nur-Sultan", parameter="PM2.5 - Principal", unit="UG/M3"):
    y, m, d = stamp[:10].split("-")
    return f"{site},{parameter},{stamp},{y},{m},{d},00,-999.0,-999,N/A,{value},{unit},1 Hr,{qc}"


def file(*lines):
    return ("\n".join([",".join(ed.HEADER), *lines]) + "\n").encode()


def clock(hour):
    return f"{(hour - 1) % 12 + 1:02d}:00 {'AM' if hour % 24 < 12 else 'PM'}"


def full_day(**kw):
    return [line(f"2018-01-01 {clock(h)}", h, **kw) for h in range(1, 24)] + [line("2018-01-02 12:00 AM", 24, **kw)]


def rows(raw):
    return ed.transform(raw).sort("location", "date").rows(named=True)


def test_a_day_runs_from_one_am_to_midnight():
    (row,) = rows({"a": file(*full_day())})
    assert row == {
        "series": "pm25", "location": "post-nur-sultan", "date": "2018-01-01", "mean": 12.5, "max_hour": 24.0, "hours": 24,
        "status": "derived",
    }  # fmt: skip


def test_the_contract_accepts_the_table():
    contract = load_contract("airdata/embassy-daily")
    table = ed.transform({"a": file(*full_day())})
    assert table.columns == contract.columns
    assert [e for e in validate(contract, table, None).errors if "rows, the contract requires" not in e] == []


def test_missing_codes_and_unusable_hours_do_not_count_but_small_negatives_do():
    lines = full_day()
    lines[0] = line("2018-01-01 01:00 AM", "-999.0")  # flagged Valid in the source
    lines[1] = line("2018-01-01 02:00 AM", 500, "Invalid")
    lines[2] = line("2018-01-01 03:00 AM", "-3.0")
    (row,) = rows({"a": file(*lines)})
    assert row["hours"] == 22 and row["max_hour"] == 24.0
    assert row["mean"] == round((sum(range(4, 25)) - 3) / 22, 2)


def test_a_mean_needs_eighteen_hours():
    (row,) = rows({"a": file(*full_day()[:18])})
    assert row["hours"] == 18 and row["mean"] is not None
    (row,) = rows({"a": file(*full_day()[:17])})
    assert row["hours"] == 17 and row["mean"] is None and row["max_hour"] == 17.0


def test_a_site_filed_in_two_folders_is_counted_once():
    both = {"Astana/x": file(*full_day(site="Astana")), "Nur-Sultan/x": file(*full_day(site="Astana"))}
    (row,) = rows(both)
    assert row["location"] == "post-astana" and row["hours"] == 24


def test_two_hours_under_one_stamp_in_one_file_both_count():
    (row,) = rows({"a": file(*full_day(), line("2018-01-01 03:00 AM", 24))})
    assert row["hours"] == 25


def test_ozone_is_its_own_series():
    (row,) = rows({"a": file(*full_day(parameter="O3", unit="PPB", site="N'Djamena"))})
    assert (row["series"], row["location"]) == ("ozone", "post-ndjamena")


@pytest.mark.parametrize("change", [{"unit": "PPB"}, {"parameter": "NO2"}, {"qc": "Good"}])
def test_an_unexpected_unit_parameter_or_flag_stops_the_run(change):
    with pytest.raises(ValueError, match="unexpected"):
        ed.transform({"a": file(line("2018-01-01 01:00 AM", 1, **change))})


def test_unexpected_columns_stop_the_run():
    with pytest.raises(ValueError, match="columns"):
        ed.transform({"a": file().replace(b"Raw Conc.", b"Value")})


class Listing:
    def __init__(self, pages):
        self.pages, self.markers = pages, []

    def get(self, url, *, params):
        self.markers.append(params.get("marker"))
        keys, more = self.pages[len(self.markers) - 1]
        body = "".join(f"<Key>{ed.PREFIX}{k}</Key>" for k in keys) + f"<IsTruncated>{str(more).lower()}</IsTruncated>"
        return body.encode()


def test_the_listing_is_read_to_its_end_and_monthly_files_are_left_out():
    a, b = "Lima/2016/Lima_PM2.5_2016_YTD.csv", "Doha/2024/Doha_OZONE_2024_YTD.csv"
    ctx = Listing([(["Lima/2016/Lima_PM2.5_2016_01_MTD.csv", a], True), ([b], False)])
    assert ed.resources(ctx) == {a: ed.FILES + ed.PREFIX + a, b: ed.FILES + ed.PREFIX + b}
    assert ctx.markers == [None, ed.PREFIX + a]


def test_a_stuck_listing_or_an_unknown_yearly_name_stops_the_run():
    with pytest.raises(ValueError, match="advance"):
        ed.resources(Listing([(["x"], True), (["x"], True)]))
    with pytest.raises(ValueError, match="yearly file name"):
        ed.resources(Listing([(["Lima/2016/Lima_NO2_2016_YTD.csv"], False)]))
