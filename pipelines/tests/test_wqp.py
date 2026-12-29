import io
import zipfile
from datetime import date

import httpx
import pytest

from datasites_core import acquire as a
from datasites_core import wqp


def zipped(rows):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("resultphyschem.csv", "OrganizationIdentifier,Comment\n" + "".join(f'X,"line {i}\nbreak"\n' for i in range(rows)))
    return out.getvalue()


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_windows_cover_every_day_once():
    spans = list(wqp.windows(date(2026, 12, 2)))
    assert spans[0][0] == wqp.FIRST and spans[-1][1] == date(2026, 12, 2)
    assert all((b[0] - a[1]).days == 1 for a, b in zip(spans, spans[1:]))
    (a1, b1), (a2, b2) = wqp.halves(date(2020, 1, 1), date(2020, 1, 2))
    assert (a1, b1, a2, b2) == (date(2020, 1, 1), date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 2))


def test_a_short_answer_is_not_kept(tmp_path):
    handler = lambda r: httpx.Response(200, content=zipped(2), headers={"total-result-count": "3"})  # noqa: E731
    with pytest.raises(ValueError, match="2 rows, the portal said 3"):
        wqp.fetch_window(client(handler), tmp_path, "10", date(2020, 1, 1), date(2020, 12, 31), sleep=lambda s: None)
    assert not list(tmp_path.glob("files/*/*"))


def test_a_truncated_zip_is_not_kept(tmp_path):
    handler = lambda r: httpx.Response(200, content=zipped(2)[:-30], headers={"total-result-count": "2"})  # noqa: E731
    with pytest.raises(ValueError, match="BadZipFile"):
        wqp.fetch_window(client(handler), tmp_path, "10", date(2020, 1, 1), date(2020, 12, 31), sleep=lambda s: None)


def test_big_windows_are_split_reruns_skip_and_the_gap_to_the_state_total_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(wqp, "SPLIT", 5)
    monkeypatch.setattr(wqp, "windows", lambda today: iter([(date(2020, 1, 1), date(2020, 1, 2))]))
    gets = []

    def handler(request):
        p = request.url.params
        if request.method == "HEAD":
            return httpx.Response(200, headers={"total-result-count": "9"})
        gets.append((p["startDateLo"], p["startDateHi"]))
        n = 8 if p["startDateLo"] != p["startDateHi"] else 4
        return httpx.Response(200, content=zipped(n), headers={"total-result-count": str(n)})

    def go():
        return wqp.run_state(client(handler), tmp_path, "10", date(2026, 12, 2), refresh_days=0, min_free_gb=0, pause=0, sleep=lambda s: None)

    assert go() and len(gets) == 3
    assert go() and len(gets) == 3  # nothing fetched again
    assert [r["rows"] for r in a.read_ledger(tmp_path)] == [4, 4]
    assert '"difference": 1' in (tmp_path / "totals.jsonl").read_text()


def stations_zip(rows):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("station.csv", "MonitoringLocationIdentifier,MonitoringLocationName\n" + "".join(f'S-{i},"a\nb"\n' for i in range(rows)))
    return out.getvalue()


def test_a_station_list_is_kept_only_with_the_announced_count(tmp_path):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        n = 3 if len(seen) > 1 else 2
        return httpx.Response(200, content=stations_zip(n), headers={"total-site-count": "3"})

    row = wqp.fetch_stations(client(handler), tmp_path, "44", sleep=lambda s: None)
    assert len(seen) == 2 and "Station/search?statecode=US:44" in seen[0]  # the short first answer was retried
    assert row["rows"] == 3 and (tmp_path / "files" / row["sha256"] / "wqp-stations-44.zip").exists()


# --- failures, disk space and the command ---


def answer(rows, header="total-result-count", count=None):
    return httpx.Response(
        200,
        content=zipped(rows),
        headers={header: str(rows if count is None else count)},
    )


def test_a_zip_must_hold_exactly_one_file(tmp_path):
    path = tmp_path / "two.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("a.csv", "x")
        z.writestr("b.csv", "x")
    with pytest.raises(ValueError, match="expected one file in the ZIP, found 2"):
        wqp.count_rows(path)


def test_an_answer_without_a_count_is_never_kept(tmp_path):
    c = client(lambda r: httpx.Response(200, content=zipped(1)))
    waits = []
    with pytest.raises(ValueError, match="no result count"):
        wqp.fetch_window(
            c, tmp_path, "10", date(2020, 1, 1), date(2020, 12, 31), sleep=waits.append
        )
    assert waits == [30, 60, 90, 120]
    with pytest.raises(ValueError, match="no site count"):
        wqp.fetch_stations(c, tmp_path, "10", sleep=lambda s: None)
    assert not (tmp_path / "files").exists()


def test_a_failed_window_is_logged_and_the_others_still_run(tmp_path, monkeypatch):
    spans = [
        (date(2019, 1, 1), date(2019, 12, 31)),
        (date(2020, 1, 1), date(2020, 12, 31)),
    ]
    monkeypatch.setattr(wqp, "windows", lambda today: iter(spans))

    def handler(request):
        if request.method == "HEAD":
            return httpx.Response(200, headers={"total-result-count": "5"})
        return (
            answer(2, count=3)
            if "startDateLo=01-01-2019" in str(request.url)
            else answer(2)
        )

    options = {"refresh_days": 0, "min_free_gb": 0, "pause": 0, "sleep": lambda s: None}
    assert (
        wqp.run_state(client(handler), tmp_path, "10", date(2026, 1, 1), **options)
        is False
    )
    assert [r["from"] for r in a.read_ledger(tmp_path)] == ["2020-01-01"]
    assert '"from": "2019-01-01"' in (tmp_path / "failures.jsonl").read_text()
    totals = (tmp_path / "totals.jsonl").read_text()
    assert '"complete": false' in totals and '"difference": 3' in totals


def test_a_run_stops_before_the_disk_fills(tmp_path):
    with pytest.raises(RuntimeError, match="GB free; stopping"):
        wqp.run_state(
            client(None),
            tmp_path,
            "10",
            date(2026, 1, 1),
            refresh_days=0,
            min_free_gb=1e9,
            pause=0,
        )


@pytest.fixture
def command(monkeypatch, tmp_path):
    """Runs the command against a handler, for one state and one window."""
    real = httpx.Client
    monkeypatch.setattr(
        wqp, "windows", lambda today: iter([(date(2020, 1, 1), date(2020, 12, 31))])
    )
    monkeypatch.setattr(wqp, "MAX_TRIES", 1)
    monkeypatch.setattr(wqp.time, "sleep", lambda s: None)
    monkeypatch.setattr(wqp.fetch_window, "__kwdefaults__", {"sleep": lambda s: None})
    monkeypatch.setattr(wqp.fetch_stations, "__kwdefaults__", {"sleep": lambda s: None})
    monkeypatch.setattr(wqp.run_state, "__kwdefaults__", {"sleep": lambda s: None})

    def go(handler, *args):
        monkeypatch.setattr(
            wqp.httpx,
            "Client",
            lambda **kwargs: real(transport=httpx.MockTransport(handler)),
        )
        return wqp.main(
            [
                "--dest",
                str(tmp_path),
                "--states",
                "10",
                "44",
                "--min-free-gb",
                "0",
                "--pause",
                "0",
                *args,
            ]
        )

    return go


def test_the_command_fetches_results_or_stations_by_state(command, tmp_path):
    def handler(request):
        if "/Station/" in str(request.url):
            return httpx.Response(
                200, content=stations_zip(2), headers={"total-site-count": "2"}
            )
        return (
            httpx.Response(200, headers={"total-result-count": "1"})
            if request.method == "HEAD"
            else answer(1)
        )

    assert command(handler) == 0
    assert [r["state"] for r in a.read_ledger(tmp_path / "wqp")] == ["10", "44"]
    assert command(handler, "--stations") == 0
    assert [r["name"] for r in a.read_ledger(tmp_path / "wqp-stations")] == [
        "wqp-stations-10.zip",
        "wqp-stations-44.zip",
    ]


def test_the_command_stops_when_refused_but_not_for_one_bad_state(command, capsys):
    seen = []

    def refuse(request):
        seen.append(request)
        return httpx.Response(403)

    assert command(refuse) == 1 and len(seen) == 1
    assert "the portal refused a request, stopping" in capsys.readouterr().err
    assert (
        command(lambda r: httpx.Response(200, content=b"no count"), "--stations") == 1
    )
    err = capsys.readouterr().err
    assert "10: ValueError" in err and "44: ValueError" in err
